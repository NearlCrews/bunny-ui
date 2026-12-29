# Shared host radio access

This package contains protocol-neutral host access used by trusted radio adapters. It does not decode mesh packets, choose sources, own reconnect policy, access storage, or expose application routes.

The serial opener takes an advisory exclusive descriptor lock before configuring raw 8N1 mode. It keeps queued input, avoids explicit modem-line changes, and leaves hang-up-on-close disabled. Kernel drivers can still change modem lines; device-specific behavior needs separate physical acceptance.

The Bluetooth factory resolves one exact address from BlueZ's cached registry and requires prior pairing. It does not search or pair. Two other modules do, each for one caller. `search.py` asks BlueZ for radios that advertise the Meshtastic service, for a fixed time, and stops that search. `pairing.py` pairs one exact address and answers only the request for a code of that device. It uses its own connection to the bus, so it does not become the default agent of the host. Existing connections are refused unless the caller supplies current, explicit host reservation authority. Authorized recovery disconnects only the exact paired device through the daemon that reported it and confirms fresh disconnected state before creating a client. Host reservations are an operational grant, not operating-system isolation or inferred ownership.

Shared byte streams keep serial reads and writes cancelable and make each serial close run once. Adapters choose their bounded read sizes and keep protocol framing separate. Shared operation deadlines, health counters, and bounded cleanup preserve cancellation and distinguish a backend failure from an expired operation deadline. Reconnect policy and source admission remain in the runtime.

The shared finite exception codes exclude backend text, endpoints, packet bodies, and credentials. The Meshtastic package keeps compatibility imports while both protocol adapters use the same host ownership policy. Tests use PTYs, fictional clients, and a private fake daemon; they do not require host devices or Bluetooth access.
