# Contabo

**Untested.** Written from the [official API description](https://api.contabo.com/), never run against a real account.

Pass `client_id`, `client_secret`, `username` and `password` from the Customer Control Panel. Kiwi keeps these four values in the fleet's secret token. Each process requests an OAuth2 access token, used only in memory. Every HTTP request has its own `x-request-id`. Sign-in checks read access with one instance. `account` returns the API username and, when there is an instance, the customer ID and tenant from its record.

## Renting and cancelling

**Creating an instance costs money.** Kiwi requests an initial period of one month. Pass a product ID as `offer` and a region as `place`. The optional `image` argument supplies an image ID. Without it Kiwi omits `imageId`. Specify the image if you need a particular OS. Use an existing SSH secret ID for `ssh_key`. Kiwi passes `user_data` as text.

`offers` lists products available relative to your existing instances. It reports the base server price (`vsPrice`) and observed regions, excluding options requiring relocation. Check fees and availability before ordering. An empty account has no such offers.

Kiwi checks all instance names and display names before sending one order. A unique exact match returns its ID and name without comparing settings. After a lost reply, check that the order is visible before retrying with the same name. Avoid concurrent orders with the same name.

**`delete` requests cancellation.** It sends one cancellation for the supplied instance ID, leaving the date to Contabo. Cancellation takes effect on the `cancelDate` returned in the result. Do not assume service or billing stops when you submit the request.

## Power and recovery

The action receipt names the command and instance. Kiwi polls the instance status until the requested state, an error or the 15-minute limit. Power off asks the guest to shut down first. If still running after 60 seconds, Kiwi requests a hard stop.

`rescue_on` reboots into rescue, reusing the instance's SSH key IDs when available. `rescue_off` restarts an instance in rescue to boot its installed system. Snapshot names must be unique on the selected instance for rollback or deletion. Rollback overwrites the disk. `snapshot_problems` checks state locally. Power off first for an offline snapshot.

## Not there yet

The description gives no general catalogue of new rentals, pollable action status, snapshot dry run, boot order or CPU architecture (`arch` is `null`). The primary disk capacity cannot identify a replacement or support formatting. Importing an image by URL cannot attach Kiwi install media. The `disks` and `media` groups are omitted.
