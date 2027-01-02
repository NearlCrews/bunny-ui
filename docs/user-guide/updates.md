# Get a new version of BunnyUI

When there is a newer version, **Settings** in the menu gets a badge, and its first row names the version. Only administrators see this. If the menu is closed, its button gets a mark.

Open **Settings → Updates** to see:

- the version that you have, and when BunnyUI last looked
- what changed in each version after yours
- the command that updates this installation

Run the command on the computer that runs BunnyUI. The [deployment guide](../../deploy/README.md#updates) explains what it does, and how to go back. If you did not use the installer of BunnyUI, update it the way you installed it.

## Update from the page

You can turn on a button for this. On the computer that runs BunnyUI, run once:

```bash
./deploy/compose.sh up --update-button
```

This needs Linux with systemd, and a BunnyUI that you installed with its installer and did not build yourself. If something is missing, the command says what, and changes nothing. After that, **Update** on the page starts the same update as the command.

Before you select it, finish text that you have not sent, in every open tab. BunnyUI saves its data first if the new version changes it. Then it restarts, and does not answer for a few minutes. The page waits for it, and then offers to load the new version.

- **If the new version does not start,** BunnyUI goes back to the version from before by itself, with its data. The page says so.
- **If only a part of it fails later, or BunnyUI could not go back,** the page shows the reason and the command to run.
- **If BunnyUI does not answer for 15 minutes,** the page shows the command that finishes the update, and where its messages are.
- **If the power fails or something else stops the update in the middle,** BunnyUI finishes it. After a power failure, it does so when the computer starts again.

Only an administrator who signed in with a browser can select **Update**. An API key cannot. The button can start this one update, and nothing else. The next one can start 10 minutes later at the earliest.

To turn the button off and remove everything that belongs to it:

```bash
./deploy/compose.sh up --update-button off
```

## Skip a version

Select **Skip this version** to remove the badge. The page still shows the changes, and **Show it again** brings the badge back. A later version gets a badge of its own. The choice applies to this BunnyUI, and not only to your browser.

## What BunnyUI asks GitHub

BunnyUI gets the public list of its versions from GitHub. It asks while an administrator has BunnyUI open, and at most every 6 hours. GitHub sees your internet address and the time. The request is the same for everyone. It does not name your version, your installation, or your mesh.

To stop this, turn off **Look for new versions** on the same page. BunnyUI then asks nothing.

If GitHub does not answer, the page says so. BunnyUI checks again later, and everything else works as before.
