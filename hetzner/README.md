# Hetzner Cloud

**Untested.** Written from the [official API description](https://docs.hetzner.cloud/), never run against a real account.

Sign in with the project's `token`. Kiwi checks it by asking for one server. This works even for an empty project. `account` can confirm access but cannot identify the project or its owner from that response. Use a read/write token for changes.

## Renting and deleting

`offers` lists server types by name, with the available locations in `places`. Each entry in `price` is the gross monthly price for one location. Choose a type and location with `offer` and `place`. The default `image` is `ubuntu-24.04`. You can supply a different image name or ID as a string. `ssh_key` is the name or ID of a key already in the project. Kiwi passes `user_data` as text.

**Creating a server costs money.** Kiwi checks every page for the exact name before placing one order. If a reply is lost, check the project, then retry with the same name once the server is visible. A unique match returns its ID and name even if the requested settings differ. Avoid concurrent orders with the same name. `delete` removes only the given server ID.

## Power, snapshots and recovery

- Power off sends a graceful shutdown first. After the action succeeds, Kiwi allows 60 seconds for the guest to stop before cutting power if it is still running. A failed action stops the operation. The overall time limit is 15 minutes.
- Snapshot names go on the first line of the image description. Use unique names per server. `snapshot_problems` checks the current state locally. Power off first for an offline snapshot. Reverting rebuilds the server from the matching image and overwrites its disk.
- `rescue_on` enables Linux rescue for the next boot. It returns the generated password, when supplied, only in the successful answer. Keep it private. Reboot separately. `rescue` reports whether rescue is armed.
- `stored` lists public ISOs by name, or by ID when unnamed. Use that key to attach an ISO. You can check the attachment and detach it.

## Not there yet

You cannot upload your own images as install media or delete public ISOs. The media group covers the public catalogue only. There is no boot-order operation. Server details include primary disk capacity, but there is no disk format operation or reliable replacement identifier. The `disks` group is omitted. There is no snapshot dry run.
