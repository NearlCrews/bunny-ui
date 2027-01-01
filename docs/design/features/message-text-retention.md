# Message text retention

People who read Messages can see how long BunnyUI keeps message text. An administrator can change that duration in Settings, under Saved messages. The storage panel in Messages links to that page. The setting is shared by all Meshtastic networks in the installation. Channel and direct message switches still control which conversations save text. Message metadata is kept for 90 days.

## Screen check

The page answers how long BunnyUI keeps saved text. Its first control is a labeled native select and its one action is **Save**. The options are 7, 14, 30, 60, and 90 days, plus the current value if it differs. The server default is 30 days. A reader sees the current duration as text. The page uses the shared field, button, and confirmation dialog.

The read requires `messages:read`. The write requires that permission and `admin`. The request carries the revision and an idempotency key. A conflicting revision leaves the attempted change unapplied and asks the reader to reload. Load errors offer a retry, and write errors appear beside the action that failed.

Shortening retention asks for confirmation before changing the setting. The dialog names the age of text that will be deleted and says that the deletion cannot be undone. It also explains that existing backups may still contain that text. Cancel and Escape return to the select. Users can tab through the form, open the native select, and confirm or cancel using the keyboard. The same layout and controls are used at compact widths and with reduced motion.

Fixture browser tests cover both themes at 1440, 768, and 320 pixels. They also exercise change, reconsideration, read-only display, and a stale revision.
