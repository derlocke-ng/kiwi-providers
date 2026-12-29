# Amazon EC2

**Untested.** Written from the official AWS API descriptions, never run against a real account. Every call was compared with that description on 29 December 2026.

Enter `access_key_id`, `secret_access_key` and a `region` listed in [provider.yaml](provider.yaml). Include `session_token` for temporary credentials. Sign in again when they expire. The optional `image_id` is the regional AMI to launch. Leave it empty for inventory and power management.

The program signs HTTPS Query requests to regional EC2 and STS endpoints. It never uses profiles, environment variables or instance metadata to find credentials. [GetCallerIdentity](https://docs.aws.amazon.com/STS/latest/APIReference/API_GetCallerIdentity.html) checks the login and returns the account ID, caller ARN and user ID. EC2 operations need their own permissions. The clock must be accurate.

## Instances and power

Find by instance ID, exact Name tag, DNS name or IP. Ambiguous names and addresses fail. Inventory uses DescribeInstances, DescribeInstanceTypes and DescribeVolumes. Disks show EC2 device names, EBS sizes in GiB and stable volume IDs. Guest device names can differ.

Start and stop wait on the instance state for up to 15 minutes. A normal stop comes first. If EC2 still reports `stopping` after two minutes, the program asks for a forced stop once. **A forced stop risks data loss.** Check the file system afterwards. See [StopInstances](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_StopInstances.html).

## Snapshots

Only the EBS **root volume** is included. Data volumes need separate backups. An offline snapshot requires an already stopped instance. For a live snapshot, quiesce applications first. The local preflight checks power and root disk only. EC2 enforces permissions and quotas.

Creation sets the tags `Name` and `kiwi:instance`. Listing, reverting and deleting use owned snapshots with that instance tag. Keep the tag intact and use unique names. Revert [replaces the running instance's root volume](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/replace-root.html) and can reboot it. The snapshot must come from its current or a previous root volume. The old volume is kept, because deleting it would erase data that nobody agreed to erase. Kiwi names its ID. It costs money until you delete it. Snapshot creation and root replacement poll for completion. An operation may continue at AWS after Kiwi times out.

## Renting and terminating

**Creation incurs charges.** Select an AMI in the login, an instance type as `offer` and the same region as `place`. Check the AMI, networking, costs and compatibility before launching. The program uses EC2 networking defaults. `ssh_key` is the name of an existing regional EC2 key pair. Give plain text as `user_data` for base64 encoding. Either may be empty.

Creation names the instance ID at once, waits until the instance runs and returns an object with the `id`. It checks all pages for an exact Name tag first and reuses a single match. Use a fresh name for a new rental. A stable [ClientToken](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/Run_Instance_Idempotency.html) derived from the region and name protects retries while tags are still becoming visible. Keep the parameters unchanged when retrying. AWS refuses a token whose instance has been terminated. Kiwi then takes the next token for that name. AWS also refuses other settings under a used token, and Kiwi then asks for another name instead of ordering twice. Termination sends just that instance ID. **EC2 can erase volumes with DeleteOnTermination set.** Check the instance's mappings first.

## Not there yet

- EC2 fixes the boot device. `boot_order` can verify an existing EBS root for `["HDD"]` only. No ISO, disk formatting or rescue group is provided.
- Offers use DescribeInstanceTypes, without Macs and without types that are not sold on demand. With an AMI, DescribeImages supplies its architecture and root size when available. Without one, disk size is unknown. Price is null because these APIs have no price field. Instance store disks are outside this EBS inventory.
- This program uses the regional amazonaws.com endpoints in the manifest. Other partitions and custom networks at launch are outside its scope.

## Signature tests

[The AWS S3 worked examples](https://docs.aws.amazon.com/AmazonS3/latest/developerguide/sig-v4-header-based-auth.html) give known Signature Version 4 values for GET Object (a byte range of `test.txt`) and PUT Object (`test$file.text`) on 24 May 2013. The tests check both signatures offline. The stand-in also checks signed POST bodies and session headers for [EC2 Query](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/Query-Requests.html) and STS.
