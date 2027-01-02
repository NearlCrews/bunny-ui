# Pinned MeshCore SDK type boundary

These partial stubs describe only the SDK surface used by BunnyUI, pinned to meshcore 2.3.26. Public enum values match that release. The library declares event payloads as dynamic data; the adapter validates them through its own typed format boundary. The stubs do not add runtime behavior, transports, or cryptography. SDK parser and event regressions verify the installed release. Refresh this boundary when upgrading the dependency.

Upstream API reference: <https://github.com/meshcore-dev/meshcore_py>, MIT license. Enum values represent the published protocol constants.
