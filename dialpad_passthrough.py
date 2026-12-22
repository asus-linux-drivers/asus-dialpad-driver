"""Keep touches on the DialPad from moving the pointer.

While the DialPad is on, the driver grabs the physical touchpad and the
compositor reads a virtual clone of it instead (same name, ids, axes and
properties, so libinput quirks and per-device settings still apply).
``ContactForwarder`` decides what reaches the clone: a contact that touches
down where the dial claims it belongs to the dial until it lifts; every other
contact is forwarded, with the touch keys and the single-touch pointer axes
recomputed for the forwarded contacts only. A physical button pressed while
only dial contacts are down is held back until it is released.

The grab changes only while nothing touches the touchpad, so libinput sees
every touch begin and end on the same device.
"""
import select

import libevdev
from libevdev import EV_ABS

from dialpad_layout_linux import close_virtual_device

TRACKING_ID = "ABS_MT_TRACKING_ID"
FINGER_COUNT_KEYS = ("BTN_TOOL_FINGER", "BTN_TOOL_DOUBLETAP", "BTN_TOOL_TRIPLETAP",
                     "BTN_TOOL_QUADTAP", "BTN_TOOL_QUINTTAP")
BUTTONS = ("BTN_LEFT", "BTN_RIGHT", "BTN_MIDDLE")
# Like the kernel's input_mt_report_pointer_emulation(): the oldest forwarded
# contact drives the single-touch axes.
POINTER_AXES = (("ABS_X", "ABS_MT_POSITION_X"), ("ABS_Y", "ABS_MT_POSITION_Y"),
                ("ABS_PRESSURE", "ABS_MT_PRESSURE"))


def _unsent(name):
    # The kernel starts a clone's keys up, but its axes at the source's values.
    return 0 if name.startswith("BTN_") else None


class ContactForwarder:
    """Rebuild type-B touchpad frames without the contacts the dial owns.

    ``feed`` takes every physical event (also while nothing is forwarded, so the
    per-slot values the kernel does not repeat stay known); ``frame`` returns
    the clone's events for one physical frame as ``(code name, value)`` pairs.
    """

    def __init__(self, capabilities):
        self._caps = frozenset(capabilities)
        self._slot = 0
        self._slots = {}
        self._buttons = {}
        # Live contacts as slot -> (tracking id, owned by the dial).
        self._contacts = {}
        # Forwarded slots in touch-down order.
        self._order = {}
        self._sequence = 0
        self._held_back = set()
        # What the clone last received, which is what the kernel filters against.
        self._sent_slots = {}
        self._sent_slot = None
        self._sent = {}

    def feed(self, name, value):
        if name == "ABS_MT_SLOT":
            self._slot = value
        elif name.startswith("ABS_MT_"):
            self._slots.setdefault(self._slot, {})[name] = value
        elif name in BUTTONS:
            self._buttons[name] = value

    def resynchronize(self, slots, slot, buttons):
        """Replace the physical state after lost events (``slots``: index -> values)."""
        self._slots = {index: dict(values) for index, values in slots.items()}
        self._slot = slot
        self._buttons = dict(buttons)

    def frame(self, owns):
        """The clone's frame; ``owns(x, y)`` decides each contact at touch-down."""
        for slot, values in self._slots.items():
            tracking_id = values.get(TRACKING_ID, -1)
            known = self._contacts.get(slot)
            if tracking_id < 0:
                if known is not None:
                    del self._contacts[slot]
                    self._order.pop(slot, None)
            elif known is None or known[0] != tracking_id:
                owned = bool(owns(values.get("ABS_MT_POSITION_X"), values.get("ABS_MT_POSITION_Y")))
                self._contacts[slot] = (tracking_id, owned)
                self._order.pop(slot, None)
                if not owned:
                    self._sequence += 1
                    self._order[slot] = self._sequence

        events = []
        for slot in sorted(self._slots.keys() | self._sent_slots.keys()):
            if slot in self._order:
                wanted = sorted(((name, value) for name, value in self._slots[slot].items()
                                 if name in self._caps), key=lambda item: item[0] != TRACKING_ID)
            else:
                wanted = [(TRACKING_ID, -1)]
            self._send_slot(events, slot, wanted)

        forwarded = sorted(self._order, key=self._order.get)
        count = len(forwarded)
        finger_key = FINGER_COUNT_KEYS[min(count, len(FINGER_COUNT_KEYS)) - 1] if count else None
        wanted = [("BTN_TOUCH", int(count > 0))]
        wanted += [(name, int(name == finger_key)) for name in FINGER_COUNT_KEYS]
        if forwarded:
            oldest = self._slots[forwarded[0]]
            wanted += [(axis, oldest[source]) for axis, source in POINTER_AXES if source in oldest]
        else:
            wanted.append(("ABS_PRESSURE", 0))
        for name, value in wanted:
            if name in self._caps and self._sent.get(name, _unsent(name)) != value:
                events.append((name, value))
                self._sent[name] = value

        dial_only = bool(self._contacts) and not self._order
        for name in BUTTONS:
            if name not in self._caps:
                continue
            pressed = self._buttons.get(name, 0)
            if not pressed:
                self._held_back.discard(name)
                if self._sent.get(name, 0):
                    events.append((name, 0))
                    self._sent[name] = 0
            elif not self._sent.get(name, 0) and name not in self._held_back:
                if dial_only:
                    self._held_back.add(name)
                else:
                    events.append((name, 1))
                    self._sent[name] = 1
        return events + [("SYN_REPORT", 0)] if events else []

    def release(self):
        """Lift whatever the clone still holds; forget contact ownership."""
        events = []
        for slot in sorted(self._sent_slots):
            self._send_slot(events, slot, [(TRACKING_ID, -1)])
        for name, value in self._sent.items():
            if value and (name.startswith("BTN_") or name == "ABS_PRESSURE"):
                events.append((name, 0))
                self._sent[name] = 0
        self._contacts.clear()
        self._order.clear()
        self._held_back.clear()
        return events + [("SYN_REPORT", 0)] if events else []

    def _send_slot(self, events, slot, wanted):
        sent = self._sent_slots.setdefault(slot, {})
        changes = [(name, value) for name, value in wanted
                   if sent.get(name, -1 if name == TRACKING_ID else None) != value]
        if changes:
            if self._sent_slot != slot:
                events.append(("ABS_MT_SLOT", slot))
                self._sent_slot = slot
            events += changes
            sent.update(changes)


class TouchpadPassthrough:
    """The physical touchpad's grab and its virtual clone."""

    def __init__(self, source, clone):
        self.source, self.clone = source, clone
        abs_codes = clone.evbits.get(libevdev.EV_ABS, [])
        key_codes = clone.evbits.get(libevdev.EV_KEY, [])
        self._mt_codes = [code for code in abs_codes
                          if code.name.startswith("ABS_MT_") and code != EV_ABS.ABS_MT_SLOT]
        self._button_codes = [code for code in key_codes if code.name in BUTTONS]
        self._codes = {code.name: code for code in (*abs_codes, *key_codes)}
        self._codes["SYN_REPORT"] = libevdev.EV_SYN.SYN_REPORT
        self.forwarder = ContactForwarder(self._codes)
        self.grabbed = False

    @classmethod
    def create(cls, source):
        """Clone ``source``; None for a touchpad without multitouch slots."""
        if source.num_slots is None:
            return None
        return cls(source, source.create_uinput_device())

    def feed(self, name, value):
        self.forwarder.feed(name, value)

    def resynchronize(self):
        """Reload the physical state from libevdev after its sync."""
        slots = {index: {code.name: slot[code] for code in self._mt_codes}
                 for index, slot in enumerate(self.source.slots)}
        buttons = {code.name: self.source.value[code] for code in self._button_codes}
        self.forwarder.resynchronize(slots, self.source.current_slot, buttons)

    def flush(self, owns):
        """Forward one complete physical frame while the touchpad is grabbed."""
        if self.grabbed:
            self._send(self.forwarder.frame(owns))

    def set_grabbed(self, grabbed):
        """Switch ownership; call only while nothing touches the touchpad.

        Returns False when input is already waiting, so the caller retries
        after reading it instead of hiding a new touch-down from libinput.
        """
        if grabbed == self.grabbed:
            return True
        if grabbed:
            if select.select([self.source.fd], [], [], 0)[0]:
                return False
            self.source.grab()
        else:
            self._send(self.forwarder.release())
            self.source.ungrab()
        self.grabbed = grabbed
        return True

    def close(self):
        try:
            if self.grabbed:
                self._send(self.forwarder.release())
                self.source.ungrab()
        finally:
            self.grabbed = False
            close_virtual_device(self.clone)

    def _send(self, events):
        if events:
            self.clone.send_events([libevdev.InputEvent(self._codes[name], value)
                                    for name, value in events])
