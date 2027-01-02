# Changelog

What changed for people who run BunnyUI. Each version has container images on the [releases page](https://github.com/NearlCrews/bunny-ui/releases), except 0.1.0. To update, follow the [Docker deployment guide](deploy/README.md).

## 0.1.7 (2027-01-02)

### Messages

- **Who wrote, and how well you heard it.** Each radio has a colored circle with its short name. The line below a message says how it arrived, such as **2 hops · 5.5 dB**, with bars for the signal. MQTT shows no signal.
- **Replies to you.** A message that answers you or mentions your radio has a mark. A button above the text field counts those that wait and takes you to each of them.
- **Threads.** A message with answers says how many, and selecting that shows only this exchange. Each reply shows the message it answers, and selecting that quote takes you there and back.
- **Mentions.** A mentioned radio now appears with its name instead of its ID.
- **Search.** Search the saved text of every conversation or of one, and narrow it by sender and date. Open a match in its conversation and step through the others with **Prev** and **Next**. The search runs on your server.
- **Catch up.** The menu shows how many messages are unread. A conversation opens at the first one, **For you** lists direct messages and replies to you, and **Next unread** and, under **Unread**, **Mark all read** do the rest.
- **Writing.** The text field starts with two lines and grows with your message, keeps a draft for each conversation, and shows how much room is left before the limit of the radio. **+** adds emoji, quick replies, and mentions.
- **Reactions and actions.** React, reply, copy, and details are on every message. Equal reactions are counted together, with the names of who sent them.
- **After you send.** Each message says what BunnyUI saw happen: waiting, handed to the radio, sent, or delivered. If it was not sent, the message says why and what you can do next.
- **Width.** Drag the edge between the messages and the map to make the messages wider. Your browser keeps the width.

### On the map

- **Center on my radios** in the map legend shows all your own radios again after you moved the map.

### Saved messages

- BunnyUI now saves the text of channel messages by default. When you update, this turns on for every channel for which nobody made a choice. Older text is not added. Select **Stop saving messages** in a channel to turn it off.
- Choose how long message text is kept under **Settings → Saved messages**. The default stays at 30 days, and the longest time is 90 days.

### Installing

- The first `./deploy/compose.sh up` gets the newest release. Setting `BUNNY_UI_IMAGE` is no longer necessary. To build the checkout as before, use `up --build`.
- Later starts keep the installed version, and also work without internet. `./deploy/compose.sh update` gets the newest one.
- The installer remembers the port, the address, and the trusted proxies that you gave it. `BUNNY_UI_TRUSTED_PROXY_IPS=host` means a proxy on this computer.
- **Your first radio takes fewer steps.** A new installation looks for radios on USB and in your home network by itself. `up` prints a link for your account, and the next page lists the radios with a **Connect** button.
- `up --bluetooth` adds Bluetooth, and `up --no-usb` turns the search off. The installer remembers the choice. An earlier installation gets no new access until you run `up --usb`.
- **Add a connection** searches at once. With `--usb`, this now includes your network, and a new radio on USB connects without the question **Is this your radio?**
- The installer says what is missing before it downloads anything: Docker, its Compose plugin, the right to use Docker, or a free port.
- The part that looks for radios no longer runs with your user ID, unless you use Bluetooth.
- `up --phones ADDRESS` lets the Meshtastic app on phones in your home network share a radio through BunnyUI. **Settings → Phone app** shows the address to enter.
- There are now images for 64-bit ARM, next to those for x86-64. BunnyUI should work on a 64-bit Raspberry Pi 4 or 5 with 4 GB of memory, but it has not been tested on one yet.
- `backup` saves the database with one command.

### On your phone and other computers

- **BunnyUI gets its own address in Tailscale**, such as `https://bunnyui.YOUR-NETWORK.ts.net`. Select **Open it on your phone too** after your first radio, or open **Settings → Other devices**. You approve BunnyUI on a page of Tailscale, so you need no token and no proxy. A QR code brings the address to your phone.
- On a computer without a screen, such as a Raspberry Pi, `./deploy/compose.sh up --tailscale` prints the link to approve BunnyUI. Then it prints the address where you create your account.
- The Meshtastic app can use the same name, without a token. Turn on a connection under **Settings → Phone app**, and choose **Use bunnyui** on the page of its Tailscale name. Only devices of the Tailscale account that approved BunnyUI can connect.
- Only devices that your Tailscale rules allow can reach the address, and never the public internet. Everyone still signs in to BunnyUI. The local address keeps working.
- An installation that already exists changes nothing until an administrator asks for the address.

### Updates

- **Settings → Updates** says when there is a new version, what changed in each one after yours, and which command installs it. Administrators see a badge in the menu. Select **Skip this version** to wait for the next one.
- `./deploy/compose.sh up --update-button` adds a button to that page, which starts the same update as the command. It needs Linux with systemd, and is off until you turn it on.
- For this, BunnyUI asks GitHub for the public list of its versions, at most every 6 hours while an administrator has it open. GitHub sees your internet address, and nothing about your mesh. You can turn this off on the same page.

### Fixed

- The Meshtastic app no longer reports a public key mismatch for your own radio when it connects through BunnyUI.
- What you open under a message, such as its details, scrolls into view.
- A conversation that opens at its newest message stays there when something else on the page takes room, so the message counts as read.
- Deleted text no longer comes back in the search results when an older search answers late, and a late answer no longer undoes the match you selected.
- **Mark all read** shows the right number afterward, also when a conversation had more than 100 unread messages.
- After **Mark all read**, a new message counts as unread again, also when the newest one was your own.
- A radio signal of exactly 0 dB now shows when the radio also reported its strength. Before, BunnyUI called it unknown.
- A crowd of reactions to an old message no longer hides those to a new message with the same packet ID.
- **Pause all sending** also stops what a phone app sends through BunnyUI.
- A phone app no longer shows a message twice when it comes back over MQTT. A message from the app does not leave if its channel was renamed while it waited.
- A message rule answers again when a radio reuses a packet ID after some time.
- A change of a radio setting keeps the same distance to other transmissions as every other request.
- **Always on** for the display counts as saved on radios that store it as their longest time.
- Live updates continue when the browser cannot start the part that the tabs share.
- BunnyUI asks before a link, **Back**, or the Escape key discards text that you typed in a form.
- If an API key could not be generated after you left its page, **Sharing and access** says so.
- The details of a connection say **Not reported** instead of 0 for a count that it never sent.
- The steps for adding a radio rest while their tab is hidden, and ask less often while BunnyUI does not answer.
- A request that takes longer than 15 seconds to send its data is refused, and old sign-in limits and audit entries of more than a year are removed.

### Updating

Run `git pull && ./deploy/compose.sh update` this time. After that, `./deploy/compose.sh update` is enough.

- An update changes the database only after it has made a backup in your home directory and has read it again.
- If the new version does not start, the version from before comes back with all its data.
- After a power failure in the middle of an update, `./deploy/compose.sh up` finishes it. If the new version does not work, it returns to the version from before.
- `./deploy/compose.sh restore` returns to the data and the version of a backup. A backup is now a directory that also names its version.

## 0.1.6 (2026-12-31)

### On the map

- While BunnyUI waits for a traceroute, its line fades slowly out and in. An answer gives each hop the color of its owner, with dots for MQTT. Without an answer, the line turns red and gets a cross.
- A traceroute no longer breaks off at a radio without a position. A dashed line joins the radios on both sides of the gap, and its label names the missing radio or says how many are missing.

### Radio management

- Change more than the name. A Heltec V4 with Meshtastic 2.8.4.069a8b4 and the client role, connected by USB, now also offers its display timeout, its modem preset, and a restart. Each one has its own permission.
- A new modem preset or a restart can take a radio off its mesh. BunnyUI says what stops working and how to get the radio back, and asks for the last four characters of the radio's ID.
- Read and change the name of a radio over the mesh, through a connected one. This works between two radios of the tested combination, if the target lists the connected radio's key as an administrator. BunnyUI accepts no answer that arrived through MQTT.
- Read the name of a MeshCore repeater. The tested combination is a RAK 3401 with MeshCore v1.19.0-a292187, connected by USB.
- A change that is queued while BunnyUI reads the state of the connected radio now waits. Before, it could be refused as if the connection were gone.

The [radio management guide](docs/user-guide/radio-management.md) explains each setting, and the [list of tested radios](docs/plans/node-management/implementation.md#tested-radios) shows what passed on hardware.

### Fixed

- The map, the radio list, and other parts of a page load again after a lost request, for example when the network of your computer changes.
- The page of a connection that was deleted right after you added it says so, and no longer keeps loading.
- BunnyUI does not send Tailscale a key again that it has already refused.

### Updating

The first start updates the database. Make a backup before you update, because an earlier version cannot use the updated database.

## 0.1.5 (2026-12-30)

### On the map

- See whose connections you are looking at. Your radios' lines are solid green, the radio you open has long dashes in a second green, and lines between other radios are short blue dashes. Traceroutes are orange, and MQTT hops are dots.
- Open **Map legend** to see what each line means. Turn on **All known connections** to see the lines between other radios too. The topology graph has the same switch, and your browser remembers the choice.
- A traceroute hop over MQTT no longer looks like a strong 0 dB radio signal. BunnyUI labels it **over MQTT**.
- On a phone, everything you open from **Tools** stays on the screen.

### Radio management

- Change the name of a radio connected by USB. An administrator first allows it under **Radio name access**. BunnyUI then previews the change and reads the name back from the radio. The first tested combination is a Heltec V4 with Meshtastic 2.8.4.069a8b4 and the client role.
- Name changes work while phone apps and MQTT share the radio. BunnyUI waits while an app is changing settings.

### Fixed

- The dot between two facts has space on both sides. Separate accents and backticks no longer overlap the next letter.

## 0.1.4 (2026-12-30)

### On the map

- Tap a radio on a phone to open its details and center it in the visible part of the map. Tap empty space to collapse the panel, then use the menu button to return.
- Route lines stay attached to radios and clusters during zoom. Map tools take less room when a radio is selected, and packet notices leave the menu button accessible.

### Radio management

- Open **Settings → Advanced → Radio management** to search the fleet and inspect each radio's identity, firmware evidence, and connections.
- The first version of the name change passed on the firmware simulator. It was not available for real radios yet.

## 0.1.3 (2026-12-30)

- Retrying a message or reaction after a lost response reuses the original send. Collapsing a conversation keeps new messages unread.
- The activity feed distinguishes MQTT delivery from evidence of a radio transmission. Expired commands are checked again before the radio can send them.
- Virtual nodes keep position and environmental telemetry separately during replay. Restarting a Meshtastic handshake discards neighbors from the interrupted response.
- The Tailscale publisher remembers a refused enrollment after a restart. MQTT connection setup saves the network, source, and channel together.
- The Docker backup guide explains how to protect recovery secrets and exclude transient data. A database index makes recent radio activity faster to load.

## 0.1.2 (2026-12-29)

- Fresh Docker installations start the Tailscale publisher alongside BunnyUI. Each radio you choose to share can have its own short device name, and the phone connection page shows the full address to enter in the Meshtastic app.
- The name form asks for the short device name before saving, and confirms when the name is saved. The connection status shows when the name is ready to use.
- An existing installation needs the [publisher upgrade](deploy/README.md#names-in-tailscale). Review any names already turned on before you enable the publisher.

## 0.1.1 (2026-12-29)

- **Latest packets** loads when the recent traffic includes a traceroute reply.

## 0.1.0 (2026-12-29)

- First public version.
