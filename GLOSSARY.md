# Philips AirPurifier Integration

Local-push Home Assistant integration for Philips air purifiers, humidifiers, and fan heaters communicating over CoAP.

## Language

**Update watchdog**:
The coordinator monitor that automatically reconnects when a device stops pushing CoAP status updates beyond its allowed silence window.
_Avoid_: connectivity watchdog, heartbeat monitor

**Missed update threshold**:
The number of consecutive missed CoAP update intervals a standard model is allowed before the update watchdog triggers a reconnect.
_Avoid_: missed package count (in user-facing copy and documentation; the internal option key remains `missed_package_count` for backward compatibility)

**Status-nudge model**:
A device model whose firmware does not answer status reads and only pushes status on a state change, requiring a transient-then-resting control write to elicit status and using a fixed 30-minute update watchdog window.
_Avoid_: push-only model (when specifically referring to models that declare a `status_nudge` sequence)
