# The name of the web page in Tailscale

BunnyUI can have a name of its own in a private Tailscale network, `bunnyui` by default. A phone or a computer in that network then opens `https://bunnyui.TAILNET.ts.net`. One radio can use the same name [for the Meshtastic app](#the-port-for-the-meshtastic-app). Other [names of virtual nodes](PUBLICATIONS.md) are separate, and work in another way.

## How a name starts

A person adds the name through a sign-in page of Tailscale. That needs no token, no tag, and no change of the access rules, and the device belongs to the account that approved it.

1. An administrator presses the button, or a person runs `./deploy/compose.sh up --tailscale` on the computer. BunnyUI stores the press with its time and the epoch of the database.
2. The publication keeper passes the press on to the publisher, for at most 30 minutes and only for the same epoch. A row in the database never starts a sign-in by itself, so a restored backup adds nothing to a network.
3. The publisher asks Tailscale for a link, and the page shows it. Whoever opens the link adds BunnyUI to **their own** network. Only the browser session of an administrator and the command on the computer get it, and it is in no log and no backup. The keeper and the app both refuse a link that is not `https://login.tailscale.com/a/...`.
4. After the approval, the publisher gets a certificate through Tailscale, and opens port 443 of the name.

If nobody approves the link within 30 minutes, the publisher deletes the new identity. A later approval of the old link then adds only an entry that never connects.

## The command of the installer

`up --tailscale [NAME]` starts BunnyUI, and then runs `python -m bunnyui.runtime.cli web-name` in the container of the app. A person who can run Docker on the computer already controls BunnyUI, so this command needs no session. The audit log names it `local-installer`.

- It presses once, shows the title and the sentences of each step as the page does, and prints only the address on its standard output.
- It ends after 30 minutes, when its input closes, or when only a person can go on, such as after an ended sign-in.
- It sets the name only once, at its start. If somebody changes or removes the name on the page while it waits, it says so, ends with status 3, and changes nothing.
- It runs after the healthy start and without the lock of the installation. Its failure never stops BunnyUI, and never brings back an earlier version.
- After an interrupted update, backup, or restore, the installer asks for a plain `up` first, because that can return to an older version.
- The installer refuses a version from before the database revision `20270101_36`, before it changes anything.

## What the publisher does

The publisher ends the encryption, and passes each request to the app through the private socket `web.sock`. See the [two ways into the app](../docs/architecture/access-model.md#transport).

- It listens only on the tailnet, on port 443 and, if a person asks for it, on port 4403. Nothing opens on the home network or on the public internet, also if the access rules allow Tailscale Funnel. Port 80 stays closed.
- It answers only to the full name that Tailscale assigned. It removes every header that claims an address or an identity, and adds the address of the connection.
- It accepts 128 connections at once, and headers of 32 KB within 10 seconds. An answer has no time limit, because the page keeps its event stream open.
- It asks for the certificate before the name counts as ready. After a failure, it tries again after 1, 5, 15, and then every 60 minutes, because Let's Encrypt limits the number of requests. The certificate puts the whole name into the [public list of certificates](https://certificate.transparency.dev).

Tailscale adds a number when another device has the name. The page works under that name too, and shows the address that Tailscale assigned. After a change of the name, the page waits for the new one for up to a minute. A name that a person gave to the device at Tailscale never changes with it, so the page then shows that one.

## The port for the Meshtastic app

Port 4403 of the name can lead to one radio. It is off until an administrator chooses **Use bunnyui** for a connection under **Settings → Phone app**. It needs no token and no tag. The connection is a normal [publication](PUBLICATIONS.md) whose `web_account` is set, so its review, its states, and **Turn off name** work as usual.

The port has no password, and the rules for `tag:bunnyui` do not apply to a device of a person. So the publisher asks Tailscale who is calling:

- Only devices of the account that approved BunnyUI get through, and only if an administrator confirmed that account for this port. Other people in the tailnet reach the sign-in page, and not the radio.
- The port stays closed if Tailscale does not answer, if the caller has a tag, or if BunnyUI itself has one. All devices with a tag count as one user.
- After another account approves BunnyUI, the port is closed until an administrator reviews it.

The keeper makes no key for such a publication, records no device, and deletes none. Deleting it closes only port 4403. Removing the name of the web page also deletes the publication. A second radio needs a name of its own, with the token and the tag.

## API

Every request needs `admin` and a browser session. An API credential receives `403 browser_session_required`.

| Request | Effect |
| --- | --- |
| `GET /api/v1/web-name` | The step with its title and sentences, and the link, command, or address that belongs to it |
| `PUT /api/v1/web-name` | Adds or changes the name. With `sign_in`, it also asks for a link |
| `DELETE /api/v1/web-name?revision=` | Signs BunnyUI out and deletes its identity |
| `GET /api/v1/web-name/qr` | The address as a QR code, in SVG |

| Step | Meaning |
| --- | --- |
| `off` | This installation has no publisher |
| `new` | Nobody asked for the name yet |
| `approve` | A person must open the link |
| `again` | The sign-in ended, the device was removed, or nobody approved it. It takes another press |
| `leave` | BunnyUI signs out, and then the name is gone |
| `wait` | BunnyUI goes on by itself, perhaps after something at Tailscale has changed: the approval of an administrator, MagicDNS, or HTTPS certificates |
| `ready` | The address works |
| `stopped` | The publisher does not run, or said nothing for 30 seconds |

## The end of the sign-in

Tailscale ends the sign-in of a device after 180 days, unless the account has another limit. The name then stops. From 14 days before, **Settings** has a mark for administrators. Another approval brings the same device and name back. To keep the name without that, turn off the key expiry of the device on the Machines page of Tailscale.

**Remove** signs the device out. Its entry stays in the list of Tailscale until a person deletes it there, and can keep the name until then. BunnyUI never uses the token of the [other names](PUBLICATIONS.md#the-stored-token) for this device.

## What a stolen publisher could do

The publisher has no database account and no stored secret. But it ends the encryption, so a person who takes it over can read the passwords and sessions of everyone who uses the Tailscale address, and act as them. The device also has the rights of the account that approved it. By default, it reaches every device of that account. To limit this, give the device a tag on the Machines page and write access rules for the tag.

The publisher has a network of its own, and reaches no other container through it.

## State

The identity is in `names/web` of the [publisher's state](PUBLICATIONS.md#state-of-the-publisher), and moves with the other names. It always has this place, so an older database finds the same device again. The last report, with the link, is in the table `web_name_status`, which a backup leaves empty.

## Tests

`publisher/web_test.go` tests the publisher against a fictional tailnet, with its own authority for certificates. `publisher/phone_test.go` does the same for port 4403, with two accounts. `backend/tests/web_name` tests the decisions, the storage, and both whole paths from a phone. No test contacts Tailscale or Let's Encrypt.
