# IONOS Cloud

**Untested.** Written from the official Cloud API v6 description, never run against a real account.

Use a Cloud API bearer token and leave `user` and `password` empty, or give both `user` and `password` and leave `token` empty. Kiwi keeps the chosen credentials. Both `sign_in` and `account` ask for one datacenter to verify access. With Basic authentication the account name is the supplied login. A token gets a generic label because the documented resources do not identify the caller.

## Using servers

Use `DATACENTER/SERVER` for every server ID. Both parts are UUIDs. Find by that ID, exact name or hostname. Names must be unique across the datacenters you can see. The program reports RAM in MB and attached volumes in GB. The volume UUID identifies the disk. Unknown CPU families give a null architecture. Intermediate VM states keep their IONOS spelling.

Power uses `start` or `stop`. The program checks the request status from the 202 response and then the VM state. The whole operation has a 15-minute limit. For boot order, put `HDD` or `CDROM` first. The program selects the configured device of that kind or the only attached one. It refuses to guess between multiple devices.

## Renting and deleting

**Creation incurs charges.** Pick a template UUID from `offers` and an existing datacenter UUID as `place`. Check availability and price with IONOS first. Give a unique name, empty `user_data` and empty `ssh_key`. This requests a server from the template alone. Arrange boot media and networking separately.

Creation returns an object with the composite `id`. A single exact name match in that datacenter returns the existing ID. Duplicate matches stop creation. If a reply is lost, check that the server appears at IONOS before retrying. The API extract provides no idempotency key and a name check cannot prevent concurrent creations or cover delays before the server appears. Delete targets only the specified server with `deleteVolumes=false`. Retained volumes can still cost money.

## Not there yet

- The supplied description has no IP fields in the server record. List rows have an empty address and details have an empty address list. The template list has no price or architecture, so those values are null.
- Only one stop operation is described. There is no separate graceful or forced shutdown option. Boot settings identify the first device only.
- SSH keys and user data appear on volumes. The server creation extract does not show how to include those volume properties in a single request.
- No disk formatting or rescue operation is described. Snapshots belong to volumes, and the snapshot list lacks the source volume or server ID needed to scope restore and removal safely.
- Own images arrive over FTPS. The description supplies no FTPS endpoint or tested certificate-checked upload flow. Upload and the rest of the media group are omitted.
