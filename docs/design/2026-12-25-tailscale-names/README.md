# Tailscale names design reference

The M5c interface passed verification with owned fixtures. The captures come from the compiled fixture on December 25, 2026. All names, radios, and addresses are fictional.

| Capture | Shows |
| --- | --- |
| [Add a name](add-name-1440.png) | The form inside a virtual node, with the notice about who can connect, and a refused label. |
| [Name change](name-change-1440.png) | The new name beside the old one, which keeps working. |
| [Deletion without proof](delete-unproven-1440.png) | The review before the old name is deleted, while no app has used the new one. |
| [Token](token-1440.png) | A stored token that expires soon, and refused text. The field never shows its content. |
| [Name conflict](name-conflict-320.png), [waiting for a key](waiting-for-key-320.png), [removed in Tailscale](removed-320.png), and [another radio](binding-changed-320.png) | Four problems at 320 pixels, each with what to do next. |
| [200% zoom](zoom-200.png) | A published name after a path with the keyboard alone. |

`tests/foundation/publications.spec.ts` creates these captures again in the ignored review cache, and checks each state for accessibility problems and sideways scrolling. Its answers come from a mock of the service, except for the token, which one test stores and deletes through the real service.

See the [feature reference](../features/virtual-nodes.md#names-in-tailscale) for behavior, and the [service guide](../../../backend/PUBLICATIONS.md) for states and limits.
