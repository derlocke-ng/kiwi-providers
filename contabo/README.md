# Contabo

**Untested.** Written from the [official API description](https://api.contabo.com/), never run against a real account. Every call was compared with that description on 29 December 2026.

Pass `client_id`, `client_secret`, `username` and `password` from the Customer Control Panel. Kiwi keeps these four values in the fleet's secret token. Each process requests an OAuth2 access token, used only in memory, and a new one shortly before it ends. Every HTTP request has its own `x-request-id`. Sign-in checks read access with one instance. `account` returns the API username and, when there is an instance, the customer ID and tenant from its record.

## Renting and cancelling

**Creating an instance costs money.** Kiwi requests an initial period of one month. Pass a product ID as `offer` and a region as `place`. The optional `image` argument supplies an image ID. Without it Kiwi omits `imageId`. Contabo then installs Ubuntu 22.04. Specify the image if you need a particular OS. The login user is `admin`, Contabo's default, not root. Use an existing SSH secret ID for `ssh_key`. Kiwi passes `user_data` as text.

`offers` lists the products and regions named in the API description. The description gives no price and no memory for them, so both are `null`. Contabo names them only for products that an existing instance could change to. Kiwi adds them where it finds them, as the full price without the discount for a change. Fees for a region or for the setup are not included. Check the price at Contabo before ordering.

Kiwi checks all instance names and display names before sending one order. It names the new instance's ID at once and waits until the instance runs. An order that waits for a payment or a verification ends with an error that names the ID. A cancelled instance does not count as a match, although it runs until its last day. A unique exact match returns its ID and name without comparing settings. After a lost reply, check that the order is visible before retrying with the same name. Avoid concurrent orders with the same name.

**`delete` requests cancellation.** It sends one cancellation for the supplied instance ID, leaving the date to Contabo. Cancellation takes effect on the `cancelDate` returned in the result. Do not assume service or billing stops when you submit the request.

## Power and recovery

The action receipt names the command and instance. Kiwi polls the instance status until the requested state, an error or the 15-minute limit. Power off asks the guest to shut down first. If still running after 60 seconds, Kiwi requests a hard stop.

`rescue_on` reboots into rescue, reusing the instance's SSH key IDs when available. `rescue_off` restarts an instance in rescue to boot its installed system. Snapshot names must be unique on the selected instance for rollback or deletion. A name has up to 30 letters, digits, spaces and dashes. Rollback overwrites the disk. **Contabo also deletes every newer snapshot with a rollback.** Kiwi refuses such a rollback until you have deleted the newer ones yourself. Contabo deletes each snapshot at a date of its own (`autoDeleteDate`). Do not use them as a backup. `snapshot_problems` checks state locally. Power off first for an offline snapshot.

## Not there yet

The description gives no prices for new rentals, pollable action status, snapshot dry run, boot order or CPU architecture (`arch` is `null`). The primary disk capacity cannot identify a replacement or support formatting. Importing an image by URL cannot attach Kiwi install media. The `disks` and `media` groups are omitted.
