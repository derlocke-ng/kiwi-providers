# kiwi-providers

These are plug-ins for kiwi-server. Each folder is one place outside your network that Kiwi can work with: rented servers (`hosting`), storage for backups (`storage`), or virtual and real machines of your own (`machines`).

From the release after 2.450.0 on, kiwi-server ships with a copy of these plug-ins, taken at one reviewed commit for each release. It never loads one from elsewhere. netcup is built into kiwi-server, which does not use the folder here.

*Untested* means: written from the provider's official API description, compared with it once more on 29 December 2026 and tested against a local stand-in, never against a real account. It stays until somebody ran the plug-in with an account. Do you have an account at one of them? Tell us in an issue what worked and what did not, without tokens or addresses.

| Provider | State | What you can do |
|---|---|---|
| [netcup](netcup/) | Untested | The same calls as kiwi-server's own. Find a rented server. Inspect or format a disk. Change power and boot order. Upload and attach install media. Use snapshots and rescue. |
| [Hetzner Cloud](hetzner/) | Untested | Find, rent or delete a server. Change power. Attach public ISOs. Use snapshots and rescue. |
| [DigitalOcean](digitalocean/) | Untested | Find, rent or delete a Droplet. Change power. Use snapshots. |
| [Contabo](contabo/) | Untested | Find, rent or cancel an instance. Change power. Use snapshots and rescue. |
| [Amazon EC2](aws/) | Untested | Find, rent or terminate an instance. Change power. Take and restore root disk snapshots. |
| [IONOS Cloud](ionos/) | Untested | Find a server in a datacenter. Change power and boot device. Rent a Cube or delete a server. |

Rent the server at netcup first. The plug-in cannot create it. It uses the [Server Control Panel API](https://www.servercontrolpanel.de/scp-core/api/v1/openapi). For an upload, SCP gives it a signed address for one PUT. Only the image goes there.

## Write a provider

1. Copy [`_template/`](_template/) to a new folder. Use the folder name as `name` in `provider.yaml`. Set the title, version and kind. Choose `hosting`, `storage` or `machines`.
2. Put a regular expression for the whole of a server ID under `ids`, so kiwi-server can tell an ID from a name or an address. A `hosting` provider says under `iso` how an install medium of one's own gets there: `way` in at most 50 characters (empty: it takes none), `how` and `cost` in a sentence. The comment above it names the page and the day it was read. Others write `iso: null`. List the API addresses under `api`. Use `[]` for a local provider. Keep one field per line. Write lists on one line. Use JSON for field records and lists of URLs.
3. Start with `sign_in` and `account`. For `keys`, declare each field's `key`, `title`, `secret` and `help`. Read the values from `args`. For `code`, leave `fields` empty.
4. Pick one group below. Write each method and test it against a local stand-in. Add the group to `can` when it works. Mark a program `status: untested` until it ran against the real service. Keep a proposal at `status: planned` with `can: []` and no program.
5. Run the check and tests from this folder. They use Python 3.11 to 3.14 and the standard library.

```sh
python3 tests/check.py
python3 -m unittest discover -s tests
```

The check asks every method, including the ones left out of `can`. Each successful path through `create` must call a method whose name starts with `_wait` or `_await`. The check recognizes simple branches and helper calls. Tests must verify the states and addresses. If it has a method `find`, that has to look for the server's ID before any name, with `return self.server(...)`. It looks for environment reads. It checks where the program writes during each call. Review new code before running it. The check cannot isolate an untrusted program.

## One question per process

Try the local example.

```sh
echo '{"do":"sign_in","args":{"name":"pear"},"token":{}}' | python3 _template/provider.py
echo '{"do":"account","args":{},"token":{"name":"pear"}}' | python3 _template/provider.py
```

Read one JSON object from standard input. Each output line is a JSON object. Flush each line. A test can set `api` in the question to point to a local server.

- Send progress as `{"say":"powering off"}`.
- On renewal, send the new token on its own private line immediately. For example, `{"token":{"name":"pear"}}`. kiwi-server saves it even if the call later fails.
- End with the result in `ok` or an error such as `{"error":{"kind":"busy","text":"The server is busy."}}`. Use `{"ok":null}` for a successful action with no result.
- Error kinds are `sign-in`, `not-found`, `busy`, `refused`, `away` and `not-able`. Use `not-able` for a method the provider does not have.

For netcup, call `sign_in` with empty arguments. Open `ok.show` and show the person `ok.code.user_code`. Pass the whole `ok.code` object back as `args.code` to `sign_in`. It contains a private device code for polling. Store the resulting `ok.token` in the fleet's secrets. Send it as `token` on later calls. The access token stays in the process.

Keep passwords, tokens, signed URLs, headers and API replies out of progress and errors. The one part of a reply that belongs in an error is the company's own sentence about a refusal: on one line, at most 200 characters, and left out when it holds a part of the login. Use standard input for credentials. Never read the environment. Only write in the working folder. kiwi-server owns the fleet, asks before erasing anything and protects servers that must stay untouched. Do only what it asks.

## Methods

Use named arguments. A server ID is text. For example, `{"do":"state","args":{"id":"7"},"token":{}}` needs a login. With a valid token it can return `{"ok":"on"}`.

- `servers` returns rows with `id`, `name`, `address` and `label`. `address` is empty while the server has none. These rows and the answer of `server` can also have `login`, the user name for SSH where it is not root, and `note`, a sentence for the person about this server.
- `find` and `server` return `id`, `name`, `addresses`, `state`, `arch`, `memory_mb`, `disks` and the original record in `raw`. Each disk has a `name`, a `size_gb` and a `key` that kiwi-server can compare before erasing it.
- `power` waits for the requested state. `upload` reads the file in pieces and checks the SHA-256 of the bytes sent.
- `reinstall` erases an existing server with a stock Linux system of the provider and gives it a start configuration. `start` has `cloud-init` (a script), `ignition` (the same for CoreOS) and `public` (the public SSH key in both). Take the form that the system reads. Return when the new system runs. If something stays that costs money, name it. Something new that costs money, such as a volume, also gets a line of its own as soon as it exists: `{"made":"volume 7"}`. kiwi-server keeps that until the reinstall is done.
- `reinstall_ready` checks everything that can stop a reinstall and changes nothing. Say "nothing was erased" in a refusal. `reinstall` calls it too, before its first change. If the reinstall costs money for a while, `reinstall:` in `provider.yaml` says so in one sentence, and kiwi-server's question has it.
- `server` also has `network` where the company's servers get no address over DHCP: `address` with its prefix length, `gateway` and `dns`.
- `offers` returns rows with `id`, `title`, `price`, `memory_mb`, `disk_gb`, `arch` and `places`. A value that the provider's API does not name is `null`. Never order something without a price before the person has seen it at the provider.
- `rescue_on` returns `active` and `password`, which kiwi-server shows to the person once. Where the company gives none, `password` is `null` and `note` says how to log in.
- `create` names the ID of the new server in its first progress line where the provider gives it before the server runs. Treat the order as billable even if a later check fails. Success requires a running server with an IP address. A private IP counts. This check does not test reachability.

The five rental plug-ins remember names in the private token. They send a token update before placing an order or accepting an existing match. Save it immediately, even on failure, and serialize calls using the latest token. Keep the token out of logs. A definite refusal of the order itself or a successful `delete` releases the name. A complete HTTP 4xx response to the order counts as a refusal except for 408, 409, 425 and 429. EC2 also requires a readable error code and treats throttling and idempotency errors as uncertain. A failure during a later check keeps the name reserved.

If a remembered name disappears, `create` stops. Check the provider console for the original order. If there is none, sign in again and order anew. A fresh login, an older token or simultaneous calls can lose this history. A plug-in cannot detect a past order that is absent from both its token and the provider's inventory.

| Group | Calls |
|---|---|
| Always | `sign_in(code?)`, `account()` |
| servers | `servers()`, `server(id)`, `find(word)` |
| disks | `disks(id)`, `format_disk(id, name)` |
| power | `state(id)`, `power(id, on)`, `boot_order(id, order)` |
| media | `upload(key, file, sha256)`, `stored()`, `attach(id, key)`, `attached(id)`, `detach(id)`, `delete_media(key)` |
| snapshots | `snapshots(id)`, `snapshot(id, name, description, online)`, `snapshot_problems(id, online)`, `revert(id, name)`, `delete_snapshot(id, name)` |
| rescue | `rescue(id)`, `rescue_on(id)`, `rescue_off(id)` |
| reinstall | `reinstall_ready(id)`<br>`reinstall(id, start)` |
| create | `offers()`, `create(name, offer, place, user_data, ssh_key)`, `delete(id)` |

## Licence

[GPL-3.0-or-later](LICENSE), as in kiwi-server.
