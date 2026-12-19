"""Hardware-independent DialPad gesture maths, ported from Turnpad's dial_gesture.py.

No evdev, display or Qt imports, so the driver and the manager can share it
and tests can exercise it directly. Angles are clockwise degrees with 0 at
the top of the dial; touchpad y grows downwards.
"""

from __future__ import annotations

import math

DEFAULT_HYSTERESIS = 3.0
DEFAULT_DEBOUNCE_MS = 30.0
MT_TOOL_PALM = 2


def touch_angle(dx: float, dy: float) -> float:
    """Clockwise angle in degrees, 0 at the top of the circle."""
    return (math.degrees(math.atan2(dy, dx)) + 90) % 360


def slice_index(angle: float, count: int) -> int:
    """The radial menu slice under ``angle`` for ``count`` slices."""
    if count <= 0:
        return 0
    return min(int((angle % 360) // (360 / count)), count - 1)


def scroll_acceleration_multiplier(degrees_per_second: float) -> int:
    """Keep slow scrolling precise while rewarding a quick spin."""
    if degrees_per_second < 55:
        return 1
    if degrees_per_second < 120:
        return 2
    if degrees_per_second < 240:
        return 3
    if degrees_per_second < 420:
        return 4
    return 6


class RotationTracker:
    """Accumulate finger rotation and report threshold crossings.

    Movements below ``hysteresis`` keep the same reference angle, so jitter
    does not accumulate but slow rotation still does. A crossing within
    ``debounce_ms`` of the previous one is deferred. ``reset()`` must run when
    the finger touches down, lifts, enters the centre or leaves the ring.
    """

    def __init__(self, hysteresis: float = DEFAULT_HYSTERESIS,
                 debounce_ms: float = DEFAULT_DEBOUNCE_MS):
        self.hysteresis = hysteresis
        self.debounce_ms = debounce_ms
        self.last_trigger_time = float("-inf")
        self.reset()

    def reset(self) -> None:
        self.last_angle = None
        self.start_angle = None
        self.accumulator = 0.0
        self.rotation_start_time = None

    def __eq__(self, other):
        return isinstance(other, RotationTracker) and vars(self) == vars(other)

    __hash__ = None

    @property
    def active(self) -> bool:
        return self.last_angle is not None

    @property
    def direction(self) -> str:
        return "clockwise" if self.accumulator > 0 else "counterclockwise"

    def update(self, angle: float, now: float, threshold: float):
        """Feed one frame; return ``(direction, degrees_per_second)`` on a crossing."""
        if self.last_angle is None:
            self.last_angle = self.start_angle = angle
            self.accumulator = 0.0
            self.rotation_start_time = now
            return None
        delta = (angle - self.last_angle + 180) % 360 - 180
        if abs(delta) >= self.hysteresis:
            self.accumulator += delta
            self.last_angle = angle
        if threshold <= 0 or abs(self.accumulator) < threshold:
            return None
        if (now - self.last_trigger_time) * 1000 < self.debounce_ms:
            return None
        direction = self.direction
        elapsed = max(now - (self.rotation_start_time if self.rotation_start_time is not None else now), 0.01)
        degrees_per_second = abs(self.accumulator) / elapsed
        self.last_trigger_time = now
        self.accumulator = 0.0
        self.rotation_start_time = now
        self.start_angle = angle
        return direction, degrees_per_second

    def progress(self, threshold: float) -> int:
        """Signed progress towards the threshold in percent."""
        if threshold <= 0:
            return 0
        return int(max(min(self.accumulator / threshold * 100, 100), -100))


def select_dial_touch(touches, locked_id, claims):
    """Choose the one touch the dial follows on a multi-touch pad.

    ``touches`` maps tracking ids to ``(x, y, tool, origin)`` where ``origin``
    is where the contact touched down. ``claims(x, y)`` tells whether the
    dial owns a touch that started there. The followed touch (``locked_id``)
    is kept while it lasts, so a resting palm or a second hand neither steals
    the dial nor hides the finger lifting. Otherwise the newest claimed touch
    wins. Contacts reported as palms are never used, and a contact that began
    outside the dial stays pointer input even if it slides onto the ring.

    Returns ``(tracking_id, x, y)`` or ``None``.
    """
    candidates = []
    for tracking_id, (x, y, tool, origin) in touches.items():
        if tracking_id is None or tracking_id < 0 or x is None or y is None:
            continue
        if tool == MT_TOOL_PALM:
            continue
        if tracking_id == locked_id:
            return tracking_id, x, y
        if origin is not None and claims(*origin):
            candidates.append((tracking_id, x, y))
    return max(candidates, key=lambda touch: touch[0]) if candidates else None


def fit_circle(points):
    """Least-squares circle through ``points`` (Kasa fit).

    Returns ``(cx, cy, radius, rms_error)`` or ``None`` for fewer than three
    points or collinear ones.
    """
    count = len(points)
    if count < 3:
        return None
    mean_x = sum(x for x, _ in points) / count
    mean_y = sum(y for _, y in points) / count
    suu = suv = svv = suuu = svvv = suvv = svuu = 0.0
    for x, y in points:
        u, v = x - mean_x, y - mean_y
        suu += u * u
        suv += u * v
        svv += v * v
        suuu += u * u * u
        svvv += v * v * v
        suvv += u * v * v
        svuu += v * u * u
    determinant = suu * svv - suv * suv
    if abs(determinant) < 1e-9:
        return None
    right_u, right_v = (suuu + suvv) / 2, (svvv + svuu) / 2
    uc = (right_u * svv - right_v * suv) / determinant
    vc = (suu * right_v - suv * right_u) / determinant
    radius = math.sqrt(uc * uc + vc * vc + (suu + svv) / count)
    cx, cy = uc + mean_x, vc + mean_y
    rms = math.sqrt(sum((math.hypot(x - cx, y - cy) - radius) ** 2 for x, y in points) / count)
    return cx, cy, radius, rms


def angular_coverage(points, cx: float, cy: float) -> float:
    """Degrees of the circle covered by ``points`` (360 minus the largest gap)."""
    if len(points) < 2:
        return 0.0
    angles = sorted(touch_angle(x - cx, y - cy) for x, y in points)
    gaps = [b - a for a, b in zip(angles, angles[1:])]
    gaps.append(angles[0] + 360 - angles[-1])
    return 360.0 - max(gaps)


class CalibrationSession:
    """Guided calibration: trace the outer ring, then the centre button.

    Fed with raw touchpad coordinates, one stroke per lift. ``state()`` uses
    stable codes (``step``, ``message``, ``error``) that the manager
    translates; nothing here is user-facing text.
    """

    STEPS = ("ring", "center")
    MIN_POINTS = 24
    # A circle fitted to part of a ring puts its centre off by millimetres.
    MIN_COVERAGE = 330.0
    MAX_RELATIVE_RMS = 0.08
    # Touchpad units, about 1 mm on the ProArt P16 touchpads (31 units/mm).
    MAX_RING_MARGIN = 30.0
    TIMEOUT_SECONDS = 120.0

    def __init__(self, now: float):
        self.started = now
        self.step_index = 0
        self.points = []
        self.circles = {}
        self.error = ""
        self.done = False
        self.cancelled = False
        # What the last finished stroke measured, for the driver log.
        self.measured = {}

    @property
    def step(self) -> str:
        return self.STEPS[min(self.step_index, len(self.STEPS) - 1)]

    @property
    def finished(self) -> bool:
        return self.done or self.cancelled

    def expired(self, now: float) -> bool:
        return now - self.started > self.TIMEOUT_SECONDS

    def add_point(self, x: float, y: float) -> bool:
        if self.finished:
            return False
        if self.points:
            last_x, last_y = self.points[-1]
            if abs(x - last_x) + abs(y - last_y) < 4:
                return False
        self.points.append((x, y))
        return True

    def finish_stroke(self) -> None:
        """Evaluate the stroke that just ended with the finger lifting."""
        if self.finished:
            return
        points, self.points = self.points, []
        fit = fit_circle(points)
        self.measured = {"points": len(points)}
        if len(points) < self.MIN_POINTS or fit is None:
            self.error = "too_short"
            return
        cx, cy, radius, rms = fit
        coverage = angular_coverage(points, cx, cy)
        self.measured.update(coverage=round(coverage), radius=round(radius), rms=round(rms, 1))
        if coverage < self.MIN_COVERAGE:
            self.error = "partial"
            return
        # A finger wobbles by the same amount around a small circle as around a
        # large one, so the centre button is held to the dial's scale.
        ring = self.circles.get("ring")
        if rms > (ring[2] if ring else radius) * self.MAX_RELATIVE_RMS:
            self.error = "not_round"
            return
        if self.step == "center":
            ring = self.circles["ring"]
            if radius >= ring[2] * 0.85 or math.hypot(cx - ring[0], cy - ring[1]) > ring[2] * 0.25:
                self.error = "not_center"
                return
        self.error = ""
        if self.step == "ring":
            # The finger wanders around the edge it follows; the dial has to
            # hold touches on either side of that path, not only its mean. A
            # shaky trace must not widen it over the pointer area around it.
            radius += min(2 * rms, self.MAX_RING_MARGIN)
        self.circles[self.step] = (cx, cy, radius)
        self.step_index += 1
        self.done = self.step_index >= len(self.STEPS)

    def result(self):
        """Layout geometry in touchpad units, or ``None`` until both steps passed."""
        if not self.done:
            return None
        ring_x, ring_y, ring_r = self.circles["ring"]
        center_r = self.circles["center"][2]
        return {
            "circle_center_x": int(round(ring_x)),
            "circle_center_y": int(round(ring_y)),
            "circle_diameter": int(round(ring_r * 2)),
            "center_button_diameter": int(round(center_r * 2)),
        }

    def state(self) -> dict:
        if self.cancelled:
            message = "cancelled"
        elif self.done:
            message = "finished"
        else:
            message = f"trace_{self.step}"
        return {
            "active": not self.finished, "step": self.step, "step_index": self.step_index,
            "steps": len(self.STEPS), "points": len(self.points), "message": message,
            "error": self.error, "done": self.done, "cancelled": self.cancelled,
            "result": self.result(),
        }
