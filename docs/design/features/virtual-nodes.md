# Phone app

The task is to use the Meshtastic app on a phone through BunnyUI, so that both share one radio. The page `Phone app` is in Settings. People see the words `phone app` and `connection`. The code, the API, and the service guides say **virtual node**. The [service guide](../../../backend/VIRTUAL_NODES.md) and the [publication guide](../../../backend/PUBLICATIONS.md) document the API and limits.

## The pages

| Address                         | Title                | What it answers                                                                  |
| ------------------------------- | -------------------- | -------------------------------------------------------------------------------- |
| `/settings/phone`               | Phone app            | Which connections exist, whether they work, and what address to enter in the app |
| `/settings/phone/new`           | New phone connection | One more connection                                                              |
| `/settings/phone/token`         | Tailscale token      | Whether BunnyUI has a working token, and how to save or delete it                |
| `/settings/phone/<id>`          | The name             | One connection: its state, its addresses, and what a person can do               |
| `/settings/phone/<id>/settings` | Change settings      | The form of one connection                                                       |
| `/settings/phone/<id>/name`     | Tailscale name       | The name of one connection in Tailscale                                          |
| `/settings/phone/<id>/name/new` | New Tailscale name   | The form for a first or a new name                                               |

Each page has at most one closed section at its end. Its label starts with `Advanced` and says what is inside, and nothing in it opens another one. The link at the top, the browser, and Escape all go back. Focus then returns to the row, link, or button that opened the page, or to the heading without one. Escape in a field does nothing, so nobody leaves a form by accident. A page for a connection that is gone says so and leads to the main page, also when somebody else deletes it while the page is open.

An answer in a form stays while a person visits another page of the phone app, such as the page of the token. The page of the connection then says that its settings have changes that are not saved. `Cancel` drops the answers. The value of the token never stays.

## The first step

Without a connection, the main page is one short form: the radio, whether the app may send messages, and `Turn on for my phone`. The other values are chosen already and stand under `Advanced: name, port, networks, and Tailscale`: the name, the port, the number of apps, where the phone can connect from, and a limit to one radio. `Save, but keep it off` is there too, and says that no phone can connect yet.

The app shows the whole mesh, as if it were connected to the radio. Nobody has to choose that. `Show only one radio in the app` is off, and its hint says when it helps: for talking to a single radio, such as one on a far roof. The field `Radio to show` then offers the radios that BunnyUI heard, and accepts an ID. An earlier version asked `What does the app show?` with two choices, and a person who tried it could not tell what they meant.

- The first radio, the first free port, and the local network are chosen. The name is `<radio> at home`. Only BunnyUI shows it, because the app shows the name of the radio.
- The button opens a review first. Nothing exists before the person confirms it. After a failure, the form keeps what was typed, and the reason is beside it. After a success, the page of the connection opens.
- Without a radio, the page leads to [adding one](adding-a-radio.md).

`Add another connection` opens the same form on its own page. The name is then in view, because it tells the connections apart.

## When it is on

On the main page, each connection is a row with its name, one line about its state, and each address to enter in the app. The line says when something needs a look. Its page has the same state in full, each address with `Copy`, `Turn off`, `Change settings`, and the name in Tailscale. A problem, a radio that is not connected, or paused sending has a sentence that says what still works. Inside a container, the service does not know the address of the computer, so the page shows the one that the browser used.

An app that still loads the radio's data is named as such, and does not count as ready.

## The advanced section

On the page of a connection: the open addresses, the radio, the time of its last settings, whether apps can change settings, the connected apps, and the refused requests. The actions are `Let apps change radio settings for 1 hour` and `Delete this connection`. On the main page, `Advanced: Tailscale` has only the row that opens the Tailscale token.

The gateway radio and another radio that an app reaches through it are always two separate facts. The page never shows the other one as the connected radio.

## Reviews before a change

Two actions open a review, and both say what becomes possible in plain words:

- `Turn on` lists each place that can connect, and says that no password protects it, that every device there can read messages and receives the channel passwords, and whether it can send as the radio.
- `Allow settings changes for 1 hour` says which settings an app can then change, and when the permission ends. A notice outside the advanced section then shows the time and `Refuse settings changes now`.

`Turn off` and `Refuse settings changes now` work at once, because they protect. A connection must be off before it can be deleted. After a deletion, the main page opens.

## Apps that only read

`Let the app send messages and requests` is on for a new connection. When it is off, BunnyUI refuses each message of an app and tells the app why. Receiving does not change.

## Names in Tailscale

The page of a connection has one row for its name in Tailscale. The page behind it shows the name, or an action to add one while the connection is on. A name shows one state, a sentence about what to do when something is wrong, the address for apps with a copy action, and the last app that connected through it. The port, the connection to Tailscale, and the last report are under `Advanced: port and last report`. The address is only what Tailscale reports. A published name also stands on the main page and on the page of the connection, as a second address.

- **Add Tailscale name** opens a short form on its own page. A notice says who can connect, that no password protects the name, and that BunnyUI cannot read the tailnet rules. Without a working token, the form says that the name waits, and links to the page of the token.
- **Turn off name** closes it at once and keeps the name for later, so it needs no review.
- **Try again** appears only when a new attempt can help and a person has to decide, because it adds a device.
- **Use bunnyui** stands beside it while the web page has a name in Tailscale that no connection uses. It asks first, and names the account whose devices can connect. For such a connection, **Change name** opens `Settings > Other devices`, because the name belongs to the page.
- **Add a Tailscale token**, or **Replace the Tailscale token**, is the first action of a name that waits for one.
- **Change name** adds the new name beside the old one. The page then labels them `New name` and `Old name`, and offers `Undo name change` and `Delete old name`. The review of a deletion says when no app has used the new name yet.
- **Review radio** appears after the connection was changed to another radio. The name stays closed until then.

**Tailscale token** is a page for administrators. It shows the state of the token and its expiry date. The main page and this page warn 14 days before that date, and when Tailscale no longer accepts the token. The value is entered in a password field, leaves the page after each attempt, and is never shown. A stored token stays in reach after the last connection is gone.

## Permissions and failures

A person with only `observe:read` sees connections, ports, and states, without addresses, Tailscale names, or actions. A direct link to a form or to the token says which permission is missing. A used port, a changed revision, and an unavailable service each have their own message. A change that another person made is never overwritten. A change that the same person makes beside an open form, such as turning the connection off, is part of that form and no conflict.

The pages refresh without moving focus, and keep an open form or review as it is.

## Components and acceptance

The pages use the shared `Advanced`, `Button`, `CopyButton`, `FactGrid`, `Field`, `LinkButton`, `LinkRow`, `Notice`, and review dialog primitives. They load on demand as one feature. The catalog holds a fictional example without API requests.

Each page has at most 70 words and 12 controls with its advanced section closed, in the states that were counted. A long name or message can add words.

Browser tests cover the single step, the complete lifecycle against the real service, connected apps, the lost radio, the paused notice, both reviews, another radio, a used port, a conflicting change, permissions, failed actions, reflow at 320 pixels, a path with the keyboard alone at 200% zoom, and automated accessibility checks. They also cover direct links to each page, the three ways back with the focus after them, a connection that is gone, and forms that stay. A second file covers the names: adding, changing, undoing, and deleting one, each problem state, the review of a radio, the token against the real service, and the view without permissions. No screen reader was tried.

The [first design](../2026-12-24-virtual-nodes/README.md) and the [design of the names](../2026-12-25-tailscale-names/README.md) show the earlier layout.
