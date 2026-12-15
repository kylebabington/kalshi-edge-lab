"""Disabled CAS-native sports ops (sports_phase2_capture_v3_cas).

Not activated. Production scheduling remains on frozen sports_phase2_capture_v2.
These modules are the ops candidate stack: capture/settle/collector over the
library capture_v3 package, with activated=false and no Windows task registration.
"""

ACTIVATED = False
PROTOCOL = "sports_phase2_capture_v3_cas"
