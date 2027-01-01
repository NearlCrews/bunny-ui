# Get a new version of BunnyUI

When there is a newer version, **Settings** in the menu gets a badge, and its first row names the version. Only administrators see this. If the menu is closed, its button gets a mark.

Open **Settings → Updates** to see:

- the version that you have, and when BunnyUI last looked
- what changed in each version after yours
- the command that updates this installation

Run the command on the computer that runs BunnyUI. The [deployment guide](../../deploy/README.md#quick-installation) explains what it does, and how to go back. If you did not use the installer of BunnyUI, the page shows no command. Update it the way you installed it.

## Skip a version

Select **Skip this version** to remove the badge. The page still shows the changes, and **Show it again** brings the badge back. A later version gets a badge of its own. The choice applies to this BunnyUI, and not only to your browser.

## What BunnyUI asks GitHub

BunnyUI gets the public list of its versions from GitHub. It asks while an administrator has BunnyUI open, and at most every 6 hours. GitHub sees your internet address and the time. The request is the same for everyone. It does not name your version, your installation, or your mesh.

To stop this, turn off **Look for new versions** on the same page. BunnyUI then asks nothing.

If GitHub does not answer, the page says so. BunnyUI tries again later, and everything else works as before.
