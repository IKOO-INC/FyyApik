# RFID Integration — Status

No RFID card provisioning, reader registry, cryptographic card authentication or Local RFID Bridge is implemented. The current demo wallet must not be connected to a reader or used for real purchases.

Planned architecture: registered school-bound readers use device identity and authenticated, signed, replay-protected HTTPS requests; the server remains the wallet authority. UID alone is not authentication. DESFire-capable card cryptography and physical readers require hardware-specific evaluation and tests. A clearly isolated simulator can precede hardware integration; no hardware connection is claimed.
