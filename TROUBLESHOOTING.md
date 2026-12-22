# Troubleshooting

These are the failures I know, under the section of the [readme](README.md) where they show up, each with what to do. Step numbers are those of the readme. For an AWS error that is not here, start with the [CloudFormation](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/troubleshooting.html) and [CDK](https://docs.aws.amazon.com/cdk/v2/guide/troubleshooting.html) troubleshooting guides.

## Requirements

### The sign-in expired

A command started after the sign-in expired stops. The AWS CLI prints `Token has expired and refresh failed`, or `The SSO session associated with this profile has expired or is otherwise invalid` for a profile without `sso_session` in `~/.aws/config`. CDK, for example in `make deploy-data`, prints `Unable to resolve AWS account to use`, and calls to the server fail too. Sign in again, then repeat the command:

```bash
aws sso login --profile <name>
```

CloudFormation finishes its work without CDK. Before you repeat a `make` command, wait until the stack check at the start of [Deploy](README.md#deploy) shows no stack of this app in a status ending in `_IN_PROGRESS` other than `REVIEW_IN_PROGRESS`.

### Check the administrator access

`aws sts get-caller-identity` shows the identity in `Arn`. A role, IAM Identity Center users included, appears as `arn:aws:sts::<account>:assumed-role/<role>/<session>`, and an IAM user as `arn:aws:iam::<account>:user/<name>`. For a role, `aws iam list-attached-role-policies --role-name <role>` must list `AdministratorAccess`. For an IAM user, look in `aws iam list-attached-user-policies --user-name <name>`, and in `aws iam list-attached-group-policies --group-name <group>` for each group that `aws iam list-groups-for-user --user-name <name>` lists.

### A `make` command ran before the Region was set

CDK then picked a Region in [its own order](https://github.com/aws/aws-cdk-cli/blob/aws-cdk%40v2.1151.0/packages/%40aws-cdk/toolkit-lib/lib/api/aws-auth/awscli-compatible.ts#L143-L178), which ends with `us-east-1`. Put your Region in the profile as [Requirements](README.md#requirements) describes, then run this. It prints one line for each stack of this app and each `CDKToolkit` in the Regions enabled for your account, starting with the Region:

```bash
for region in $(aws ec2 describe-regions --query "Regions[].RegionName" --output text); do
  aws cloudformation list-stacks --region "$region" --query "StackSummaries[?StackStatus!='DELETE_COMPLETE' && (StackName=='CDKToolkit' || StackName=='SocMcpData' || StackName=='SocMcpService')].['$region',StackName,StackStatus,CreationTime]" --output text
done
```

Stacks whose `CreationTime` is the time you ran the command are yours. Remove them as [Start again](#start-again-from-an-empty-region) describes, in a shell where you first ran `export AWS_REGION=<the Region of their line>`, and close that shell afterwards.

## Deploy

### `SocMcpData` or `SocMcpService` already exists

The stack check at the start of [Deploy](README.md#deploy) lists one of them. A status ending in `_IN_PROGRESS`, other than `REVIEW_IN_PROGRESS`, means that CloudFormation is still working: check again in a few minutes. Stacks that someone else created are their deployment; use another Region. Continue your own from the clone that deployed them. What to do depends on the [status](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/view-stack-events.html#cfn-console-view-stack-data-resources-status-codes) of each stack:

- `SocMcpData` in `CREATE_COMPLETE`, `UPDATE_COMPLETE` or `UPDATE_ROLLBACK_COMPLETE` works. Put its `KnowledgeBaseId` into `knowledge_base_id` and run steps 4 to 8; `aws cloudformation describe-stacks --stack-name SocMcpData --query "Stacks[0].Outputs[?OutputKey=='KnowledgeBaseId'].OutputValue" --output text` prints it. If step 6 says that the snapshot is already published, its documents are in place; go on with step 7.
- `SocMcpData` in `REVIEW_IN_PROGRESS` holds no template and no resources yet. In `ROLLBACK_COMPLETE` or `ROLLBACK_FAILED` it is what is left of a failed first deploy. Run the steps from step 3: it reuses a stack in `REVIEW_IN_PROGRESS`, and deletes one in `ROLLBACK_COMPLETE` or `ROLLBACK_FAILED` before it creates it again. If that first deploy ran with `protect` set to `true`, follow [The first `make deploy-data` fails with `protect` set to `true`](#the-first-make-deploy-data-fails-with-protect-set-to-true) first.
- `SocMcpService` in any of these statuses needs nothing of its own. Step 7 deploys over a working one, reuses one in `REVIEW_IN_PROGRESS`, and deletes one in `ROLLBACK_COMPLETE` or `ROLLBACK_FAILED` before it creates it again.
- Either stack in `DELETE_FAILED` is what is left of a removal that stopped, and in `UPDATE_ROLLBACK_FAILED` of a rollback that stopped. CloudFormation does not update a stack in these states. It can delete it, and after `UPDATE_ROLLBACK_FAILED` it can also continue the rollback, which returns the stack to a working state. The command of [The first `make deploy-data` fails](#the-first-make-deploy-data-fails), with the name of that stack, shows why. [Delete stack fails](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/troubleshooting.html#troubleshooting-errors-delete-stack-fails) and [Update rollback failed](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/troubleshooting.html#troubleshooting-errors-update-rollback-failed) give the way out.

To give them up, [start again](#start-again-from-an-empty-region).

### `CDKToolkit` existed before step 2

`make bootstrap` keeps its settings and [upgrades its template](https://docs.aws.amazon.com/cdk/v2/guide/ref-cli-cmd-bootstrap.html). It leaves alone a [customized template](https://docs.aws.amazon.com/cdk/v2/guide/bootstrapping-customizing.html), one whose `BootstrapVariant` is not `AWS CDK: Default Resources`, and prints `Not overwriting it with a template containing ...`. It also leaves alone a newer template and prints `Not downgrading it to version ...`. `aws cloudformation describe-stacks --stack-name CDKToolkit --query "Stacks[0].Parameters[?ParameterKey=='BootstrapVariant'].ParameterValue" --output text` prints the variant of the existing stack. Ask whoever runs the account before step 2.

### `make bootstrap` reports another account or Region

The shell points elsewhere. In that account and Region, `aws cloudformation describe-stacks --stack-name CDKToolkit --query "Stacks[0].CreationTime"` shows whether this bootstrap created `CDKToolkit` a few minutes ago. If it did, delete it as [Delete `CDKToolkit`](#delete-cdktoolkit) describes. Then fix the profile and the Region and start again from the stack check at the start of [Deploy](README.md#deploy).

### `make bootstrap` fails

If CDK says that the identity [`is not authorized to perform`](https://docs.aws.amazon.com/IAM/latest/UserGuide/troubleshoot_access-denied.html) an action, [check the administrator access](#check-the-administrator-access). Otherwise remove the cause that CDK prints and run step 2 again. If it then stops because the bucket `cdk-hnb659fds-assets-<account>-<region>` exists, delete it:

```bash
aws s3 rb s3://cdk-hnb659fds-assets-<account>-<region>
```

If that refuses because the bucket is not empty, the bucket still holds files or old versions of files, and they may belong to other CDK apps of the account. Ask whoever runs the account before you empty it as [Delete `CDKToolkit`](#delete-cdktoolkit) describes, or use another Region.

### The first `make deploy-data` fails

This shows why:

```bash
aws cloudformation describe-stack-events --stack-name SocMcpData --query "StackEvents[?contains(ResourceStatus, 'FAILED')].[LogicalResourceId,ResourceStatusReason]" --output table
```

I know two causes. The first is an old value in `knowledge_base_id`, left from an earlier deployment from the same clone. Set it to `""` and run step 3 again; CDK replaces the failed stack. The second is a Region without one of the three services of [Requirements](README.md#requirements): [start again](#start-again-from-an-empty-region) in another Region. A Region without AgentCore Runtime passes step 3 and fails at step 7.

### The first `make deploy-data` fails with `protect` set to `true`

CDK cannot delete the failed stack, and the buckets and the index that CloudFormation created stay behind, empty. The stack's events name them. The next attempt deletes the stack, and `describe-stack-events` then no longer finds those events by the stack's name, so list them first. Then turn the protection off and run step 3 again, or `make destroy`:

```bash
aws cloudformation describe-stack-events --stack-name SocMcpData --query "StackEvents[?ResourceStatus=='DELETE_SKIPPED'].[ResourceType,PhysicalResourceId]" --output table
aws cloudformation update-termination-protection --no-enable-termination-protection --stack-name SocMcpData
```

Then delete what the list names. A row `AWS::S3::Bucket` gives a bucket name, and the rows of the [index](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-s3vectors-index.html) and the [vector bucket](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-s3vectors-vectorbucket.html) give ARNs. The index goes before [its vector bucket](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-buckets-delete.html):

```bash
aws s3 rb s3://<name>
aws s3vectors delete-index --index-arn <arn>
aws s3vectors delete-vector-bucket --vector-bucket-arn <arn>
```

An `n` to the first question with `protect` set to `true` leaves an empty stack in `REVIEW_IN_PROGRESS`. Step 3 reuses it; to drop it, turn the protection off and run `make destroy`.

### `knowledge_base_id` holds a wrong ID

Loads and searches fail. Put in the ID that `aws cloudformation describe-stacks --stack-name SocMcpData --query "Stacks[0].Outputs[?OutputKey=='KnowledgeBaseId'].OutputValue" --output text` prints and run `make deploy-data` again.

### `make deploy-data` prints `DELETE_FAILED (skipped)` after `protect` was set to `true`

With `protect` set to `true`, the stack keeps the document bucket when the stack is deleted. CDK then takes out the custom resource that would empty the bucket, `DocumentsAutoDeleteObjectsCustomResourceF4151FB2`. CloudFormation fails to delete that resource, skips it and finishes the update.

In my run CDK added `this will take a few minutes to recover`; about three minutes later the deploy ended with the stack in `UPDATE_COMPLETE` and all 11 files still in the bucket. `aws cloudformation describe-stacks --stack-name SocMcpData --query "Stacks[0].StackStatus"` shows the status. Nothing else needs doing; setting `protect` back to `false` creates the resource again.

### A deploy undid a teammate's change

Every deploy makes the stacks match the clone it runs in, so a clone without a change takes it back. To bring the change back, have it committed to your private copy, run `git pull` in your clone, check with `make diff` and deploy again.

To avoid it, keep `cdk.json` committed in the private copy, as [Deploy](README.md#deploy) describes, and deploy only from an up-to-date clone of it.

`make diff` prints how the templates that CDK makes from the clone differ from the deployed ones and changes none of the stacks. It does not show termination protection, which is not part of a template, and CDK sets that from the clone's `protect` before it asks, even when you answer `n`. This shows the setting:

```bash
aws cloudformation describe-stacks --stack-name SocMcpData --query "Stacks[0].EnableTerminationProtection"
```

To put it back, set `protect` in `cdk.json` to its previous value and run `make deploy-data` again.

## Build and load documents

### The split script refuses the files

`examples/split_documents.py` stops with `the files share no folder but /` or with `the files share only <folder>, which holds your home folder`. The `doc_id` of a passage is the file's path below the deepest folder that all the given paths share, and every answer shows it. For these paths it would hold the absolute path or your home folder.

The script takes each path as you wrote it, makes it absolute, removes `.` and `..` by spelling and leaves links as they are. Run it once per folder and join the outputs. For playbooks in `~/soc-docs/playbooks/` and in `/srv/playbooks/`:

```bash
uv run python examples/split_documents.py --source playbook --version 2026-12 --out build/playbook-home.jsonl ~/soc-docs/playbooks/*.md
uv run python examples/split_documents.py --source playbook --version 2026-12 --out build/playbook-srv.jsonl /srv/playbooks/*.md
cat build/playbook-home.jsonl build/playbook-srv.jsonl > build/all.jsonl
```

If both folders hold a file of the same name, both files get the same `doc_id`. When both have text and both runs use the same `--source`, the build stops with `duplicate chunk key`. Rename one of the two files.

### The load script reports a missing manifest

The load stops with `build/documents/manifests/<name>.json does not exist; build the documents of snapshot <name>, the SnapshotId of SocMcpData`. The script loads the snapshot that the stack output `SnapshotId` names, which the last `make deploy-data` took from `snapshot_id`. The folder you gave holds no manifest of it: the build ran under another `--snapshot-id`, wrote to another `--out`, or did not run. Build under the name from the message, with your file in place of `<file>`:

```bash
uv run python scripts/build_documents.py --chunks <file> --snapshot-id <name> --out build/documents
```

Or set `snapshot_id` to the name you built, run `make diff` and `make deploy-data`, and load again.

### The load script refuses to start

`an ingestion job of SocMcpData is still running`: wait until it ends. This lists the jobs, newest first:

```bash
aws bedrock-agent list-ingestion-jobs --knowledge-base-id <KnowledgeBaseId> --data-source-id <DataSourceId> --sort-by attribute=STARTED_AT,order=DESCENDING --query "ingestionJobSummaries[].[ingestionJobId,startedAt,status]" --output table
```

`snapshot <name> is already published`: changed documents need a new `snapshot_id`. Build them under a new name and switch to it as [Build and load documents](README.md#build-and-load-documents) describes:

```bash
uv run python scripts/build_documents.py --chunks <file> --snapshot-id <new> --out build/documents
```

### A load stopped before it published the snapshot

You interrupted it, the hour ran out or the sign-in expired. The snapshot is not published until its manifest is uploaded, so the load can run again. Once no job runs, run `scripts/load-documents.sh SocMcpData build/documents` again; the command under [The load script refuses to start](#the-load-script-refuses-to-start) lists the jobs.

### The ingestion job failed or left passages unindexed

The script stops with `ingestion job <id> ended ...` or `the knowledge base holds <n> indexed documents ...` and publishes nothing. First compare `knowledge_base_id` in `cdk.json` with `KnowledgeBaseId` in the outputs of step 3. If they differ, an administrator fixes it and runs `make deploy-data`. Otherwise these show Bedrock's reasons, with the job ID from the script's message:

```bash
aws bedrock-agent get-ingestion-job --knowledge-base-id <KnowledgeBaseId> --data-source-id <DataSourceId> --ingestion-job-id <id> --query ingestionJob.failureReasons
aws bedrock-agent list-knowledge-base-documents --knowledge-base-id <KnowledgeBaseId> --data-source-id <DataSourceId> --query "documentDetails[?status!='INDEXED'].[identifier.s3.uri,status,statusReason]" --output table
```

Fix the passages they name, build again under the same name and load again. An unpublished snapshot can be replaced.

### Two loads ran at once

The check for a running job is not a lock. A second load that starts while the first is still copying its files passes the check, and the two can mix their builds in one snapshot. Build the documents again under a new `snapshot_id` and switch to it as the end of [Build and load documents](README.md#build-and-load-documents) describes, starting with:

```bash
uv run python scripts/build_documents.py --chunks <file> --snapshot-id <new name> --out build/documents
```

In a team, one person loads at a time.

### `make deploy-service` fails with `The runtime process exited unexpectedly.`

The server stops at start when the manifest of `snapshot_id` is missing from the bucket or does not describe that snapshot. CloudFormation rolls back, and a running server keeps its old snapshot. The server log tells which of the two happened. Its log group is the `RuntimeLogGroup` of your last good step 7, or the group that [Removal](README.md#removal) lists first:

```bash
aws logs tail <name> --since 1h
```

A missing manifest ends the log with an `AccessDenied` for `GetObject`. That is how S3 [answers for a missing file](https://docs.aws.amazon.com/AmazonS3/latest/API/API_GetObject.html) when the role may not list the bucket. Do steps 5 and 6 for that snapshot, then step 7 again.

A manifest that does not describe the snapshot ends the log with a `ValueError`: `manifest names snapshot <a>, not <b>` or `manifest source counts do not sum to its chunk count`. The build never writes such a file, and the load refuses a snapshot whose manifest is already in the bucket. So build and load the documents under a new `snapshot_id`, then run step 7 again.

CDK also lists errors that the server's role met during the attempt, such as `AccessDenied on logs.amazonaws.com:PutResourcePolicy`. They are not the cause: in my run the same role served every call after a good step 7.

### `make deploy-service` fails in a Region without AgentCore Runtime

Step 7 is the first step that uses AgentCore. Run `make destroy` and the rest of [Start again](#start-again-from-an-empty-region). This time choose a Region where the [AgentCore Regions page](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-regions.html) says Yes for `AgentCore Runtime microVMs V2 (ARM64)`.

### A load stops with `NoSuchBucket`

The document bucket that `SocMcpData` names in its outputs no longer exists, for example because someone deleted it outside CloudFormation. A deploy does not create it again: it [compares the new template with the previous one](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/drift-aware-change-sets.html) and does not look at the resources themselves. So [start again](#start-again-from-an-empty-region).

With `protect` set to `true`, turn the protection off by hand. Turning it off with `make deploy-data` means deploying `protect` set to `false`, and that deploy would change the bucket that no longer exists; a resource changed outside CloudFormation [can make an update fail](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/best-practices.html#donttouch). Because the stack was deployed with `protect` set to `true`, it keeps the vector index and the vector bucket when it is removed: list those two, remove the stacks and delete them:

```bash
aws cloudformation update-termination-protection --no-enable-termination-protection --stack-name SocMcpData
aws cloudformation describe-stack-resources --stack-name SocMcpData --query "StackResources[?starts_with(ResourceType, 'AWS::S3Vectors::')].[ResourceType,PhysicalResourceId]" --output table
make destroy
aws s3vectors delete-index --index-arn <arn>
aws s3vectors delete-vector-bucket --vector-bucket-arn <arn>
```

## Call

### A call fails

Read the server log, with the `RuntimeLogGroup` of step 7:

```bash
aws logs tail <RuntimeLogGroup> --since 1h
```

Each call that reaches a tool leaves one JSON line with `tool`, `snapshot_id`, `result_count`, `duration_ms` and `error_class`, which is `null` after a success. A failed search prints `search_soc failed: Error executing tool search_soc` with one of these endings:

- `: knowledge base request failed: <code>`: Bedrock refused with one of its [error codes](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_agent-runtime_Retrieve.html#API_agent-runtime_Retrieve_Errors), for example `AccessDeniedException`. `aws bedrock-agent-runtime retrieve --knowledge-base-id <KnowledgeBaseId> --retrieval-query text=test` shows Bedrock's whole message under your identity. A wrong `knowledge_base_id` causes this too.
- `: knowledge base did not answer in time`: no answer in three attempts. Ask again.
- `: snapshot <name> holds <n> documents in the requested sources, but the knowledge base returned no passage from them`, logged with `error_class` `NoResults`. Right after a load, ask again in a few minutes. Later, the Knowledge Base no longer returns them, for example because their files were deleted and a later load removed their vectors. A new snapshot, built and loaded as the end of [Build and load documents](README.md#build-and-load-documents) describes, brings them back.
- `: 1 validation error for search_socArguments`, or `: 2 validation errors ...` for two, followed by each refused argument and its limit, for example `query` and `String should have at least 3 characters`. An argument is outside the limits under [Call](README.md#call). The server refuses such a call before it searches, so the log has no line for it. Correct the argument and ask again.
- No ending: the server itself failed, and the log shows `Tool 'search_soc' raised an unexpected exception` with a traceback. Report it as an issue on the repository's GitHub page, without account IDs, ARNs, bucket names or the text of your documents.

### The example client ends with a Python traceback

Check that `aws sts get-caller-identity` answers with your identity, that the `RuntimeArn` is the one from step 7, and that the identity has the permission of [Who can call](README.md#who-can-call). If all three hold, read the server log as [A call fails](#a-call-fails) describes. A line for your call means that it reached a tool, and its `error_class` says how the tool ended.

### Get an alarm when the server fails

The stack creates none. AgentCore counts failed requests to the server in three [runtime metrics](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/observability-runtime-metrics.html) in the namespace `AWS/Bedrock-AgentCore`: `SystemErrors` for errors on its own side, `UserErrors` for invalid requests and `Throttles` for requests over the allowed rate or a quota. AWS [recommends an alarm on `SystemErrors`](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/disaster-recovery-operate.html). These commands create an SNS topic, subscribe your email address to it and set the alarm on the server's series. `create-topic` prints the `TopicArn` that the other two take:

```bash
aws sns create-topic --name soc-mcp-alarms
aws sns subscribe --topic-arn <TopicArn> --protocol email --notification-endpoint <address>
aws cloudwatch put-metric-alarm --alarm-name soc-mcp-system-errors --namespace AWS/Bedrock-AgentCore --metric-name SystemErrors --dimensions Name=Resource,Value=<RuntimeArn> Name=Operation,Value=InvokeAgentRuntime Name=Name,Value=SocMcpService::DEFAULT --statistic Sum --period 300 --evaluation-periods 1 --threshold 0 --comparison-operator GreaterThanThreshold --alarm-actions <TopicArn>
```

SNS sends the address a message whose link confirms the subscription. The link works for two days, and until it is followed the alarm notifies nobody. The alarm goes off when a 5-minute period holds at least one system error.

In `us-west-2` on 1 December 2026, the alarm [costs $0.10 a month](https://aws.amazon.com/cloudwatch/pricing/), and SNS [sends the first 1000 emails a month free](https://aws.amazon.com/sns/pricing/). `RuntimeArn` changes only when `SocMcpService` is created anew; then run `put-metric-alarm` again with the new one, and it updates the alarm.

## Removal

### `make destroy` stops at `SocMcpData`

`protect` is `true`. What to do depends on the status that `aws cloudformation describe-stacks --stack-name SocMcpData --query "Stacks[0].StackStatus" --output text` prints:

- `CREATE_COMPLETE`, `UPDATE_COMPLETE` or `UPDATE_ROLLBACK_COMPLETE`: set `protect` to `false`, run `make deploy-data` and `make destroy` again, then set `protect` back to `true` for the next deployment. Until then `aws cloudformation describe-stacks --stack-name SocMcpData` shows the stack with your documents.
- `REVIEW_IN_PROGRESS`, `ROLLBACK_COMPLETE` or `ROLLBACK_FAILED`: the first deploy did not finish, so the stack holds no documents. Follow [The first `make deploy-data` fails with `protect` set to `true`](#the-first-make-deploy-data-fails-with-protect-set-to-true). `make deploy-data` would delete a stack in the last two statuses before it creates it again, and the protection refuses that.
- Any other status, or another cause: see [Delete stack fails](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/troubleshooting.html#troubleshooting-errors-delete-stack-fails).

### Start again from an empty Region

After a failed deployment, or to clear a stray one, run `make destroy`; with `protect` set to `true`, see [the previous item](#make-destroy-stops-at-socmcpdata). Delete the log groups as [Removal](README.md#removal) describes. Delete `CDKToolkit` only if that attempt created it, as [Delete `CDKToolkit`](#delete-cdktoolkit) describes.

Then start from step 1 with `snapshot_id` set to `example` and `knowledge_base_id` set to `""`. Every output except `SnapshotId` gets a new value. Replace the `RuntimeArn` in the caller policies and in the alarm, and the `BucketName` and `KnowledgeBaseId` in the loader policy. [Give callers the new address](README.md#who-can-call).

### You no longer know the Region

Run the stack check of [Deploy](README.md#deploy) with the Region added, `aws cloudformation list-stacks --region <code> --query "StackSummaries[?StackStatus!='DELETE_COMPLETE'].[StackName,StackStatus,CreationTime]" --output table`, for each Region you may have used. Yours has `SocMcpData` or `SocMcpService` with the `CreationTime` of your deployment.

### Delete `CDKToolkit`

Delete it only if your step 2 created it, as `aws cloudformation describe-stacks --stack-name CDKToolkit --query "Stacks[0].CreationTime"` shows, and nothing else uses it. These three commands must each print `[]`. The first lists the CDK stacks of the account and Region, the second the accounts that `CDKToolkit` trusts to deploy or to look up values, and the third the images in its repository.

```bash
aws cloudformation describe-stacks --query "Stacks[?StackStatus!='DELETE_COMPLETE' && Parameters[?ParameterKey=='BootstrapVersion']].StackName" --output json
aws cloudformation describe-stacks --stack-name CDKToolkit --query "Stacks[0].Parameters[?(ParameterKey=='TrustedAccounts' || ParameterKey=='TrustedAccountsForLookup') && ParameterValue!=''].[ParameterKey,ParameterValue]" --output json
aws ecr list-images --repository-name cdk-hnb659fds-container-assets-<account>-<region> --query "imageIds[].imageDigest" --output json
```

Then delete it. `wait` checks the stack every 30 seconds. When the deletion succeeded, it returns and prints nothing; when it failed, it prints `Waiter StackDeleteComplete failed: ...`.

```bash
aws cloudformation delete-stack --stack-name CDKToolkit
aws cloudformation wait stack-delete-complete --stack-name CDKToolkit
```

Only after that failure, this command shows why:

```bash
aws cloudformation describe-stack-events --stack-name CDKToolkit --query "StackEvents[?ResourceStatus=='DELETE_FAILED'].[LogicalResourceId,ResourceStatusReason]" --output table
```

The stack keeps its bucket `cdk-hnb659fds-assets-<account>-<region>`. The bucket is versioned, and the AWS CLI cannot [empty](https://docs.aws.amazon.com/AmazonS3/latest/userguide/empty-bucket.html) it. In the [S3 console](https://console.aws.amazon.com/s3/), select the bucket, choose Empty and confirm, then select it again and [choose Delete](https://docs.aws.amazon.com/AmazonS3/latest/userguide/delete-bucket.html). The CDK files go with the bucket, so the second `make gc` of [Removal](README.md#removal) is not needed.

### Remove what you created by hand

- The role of `client_role_arn`, if you made it for this server. [Delete it](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_manage_delete.html), then set `client_role_arn` back to `""`, because a deploy that names a deleted role fails.
- The inline policies `soc-mcp-caller` and `soc-mcp-loader`, and any `sts:AssumeRole` policy you named with the same prefix. These two commands list every user and every role that holds a policy whose name starts with `soc-mcp-`, and print `[]` once none is left. `aws iam delete-user-policy --user-name <user> --policy-name <policy>` or `aws iam delete-role-policy --role-name <role> --policy-name <policy>` deletes one.

  ```bash
  aws iam get-account-authorization-details --filter User --query "UserDetailList[?UserPolicyList[?starts_with(PolicyName, 'soc-mcp-')]].[UserName, UserPolicyList[?starts_with(PolicyName, 'soc-mcp-')].PolicyName]" --output json
  aws iam get-account-authorization-details --filter Role --query "RoleDetailList[?RolePolicyList[?starts_with(PolicyName, 'soc-mcp-')]].[RoleName, RolePolicyList[?starts_with(PolicyName, 'soc-mcp-')].PolicyName]" --output json
  ```

- In IAM Identity Center, the permission sets `soc-mcp-callers` and `soc-mcp-loaders`. [Remove each from the account](https://docs.aws.amazon.com/singlesignon/latest/userguide/howtoremovepermissionset.html) on the account's Permission sets tab, then [delete it](https://docs.aws.amazon.com/singlesignon/latest/userguide/howtodeletepermissionset.html) under Permission sets.
- The alarm and its topic, if you created them. Deleting the topic deletes its subscription too:

  ```bash
  aws cloudwatch delete-alarms --alarm-names soc-mcp-system-errors
  aws sns delete-topic --topic-arn <TopicArn>
  ```

- What callers and loaders set up. Tell them that the server is gone. Whoever added it to an assistant removes it there. Each deletes the profile with `role_arn` from `~/.aws/config` if they made one, and deletes their clone.
