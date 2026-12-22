# soc-mcp-service

## What it is

soc-mcp-service is a read-only [MCP](https://modelcontextprotocol.io) server that searches your SOC documents (Wazuh documentation, MITRE ATT&CK, MISP events, playbooks) and returns each passage with the document it comes from, so an assistant answers from your own runbooks. It runs in your AWS account on [Amazon Bedrock AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agents-tools-runtime.html), and the documents live in a [Bedrock Knowledge Base](https://docs.aws.amazon.com/bedrock/latest/userguide/knowledge-base.html) with [S3 Vectors](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors.html).

## Requirements

- An AWS account and an [administrator sign-in](https://docs.aws.amazon.com/singlesignon/latest/userguide/quick-start-default-idc.html), not the root user. The deployment is billed while it exists, see [Cost](#cost).
- [AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html) 2.27.51 or later, [signed in](https://docs.aws.amazon.com/cli/latest/userguide/cli-chap-authentication.html), with your Region in its profile: `aws configure set region <region>`, after `export AWS_PROFILE=<name>` for a named profile. Export it in every new shell. CDK, the load script and the `aws` commands read the Region from the profile unless the shell sets a Region variable such as `AWS_REGION`; with no Region at all, CDK quietly picks `us-east-1`.
- A Region where the [AgentCore Regions](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-regions.html) page shows `AgentCore Runtime microVMs V2 (ARM64)` and the [S3 Vectors](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-regions-quotas.html) and [Knowledge Base](https://docs.aws.amazon.com/bedrock/latest/userguide/knowledge-base-supported.html) pages list S3 Vectors and Titan Text Embeddings V2. I use `us-west-2`.
- [Git](https://git-scm.com/downloads) and a [GitHub account](https://docs.github.com/en/get-started/start-your-journey/creating-an-account-on-github), [uv](https://docs.astral.sh/uv/getting-started/installation/) 0.13.5 or later, [Node.js](https://nodejs.org/en/download) 22 or later, `make` and `uuidgen`. On macOS run `xcode-select --install`, on Debian or Ubuntu `sudo apt install make uuid-runtime`, on Windows use [WSL](https://learn.microsoft.com/en-us/windows/wsl/install).
- Internet access: the first `make` command downloads Python 3.13, the Python packages and the CDK CLI.

Before you start, `aws sts get-caller-identity` must print your account and `aws configure list` your Region. If not, see [Requirements](TROUBLESHOOTING.md#requirements) in TROUBLESHOOTING.md. General AWS, Git and computer administration is not covered.

## Deploy

The app is two CDK stacks. `SocMcpData` holds the documents, the vectors and the Knowledge Base; `SocMcpService` runs the server, so a server update never touches the documents. You run CDK only through `make`. The stack names are fixed: an account and Region hold one deployment, and a deploy from another clone changes the same stacks.

Work in a private copy of the repository, not in a fork. Your settings go into its `cdk.json`, `client_role_arn` there holds your account ID, and a [fork of a public repository is public](https://docs.github.com/en/pull-requests/reference/forks). [Create a new private repository](https://docs.github.com/en/repositories/creating-and-managing-repositories/creating-a-new-repository) on GitHub, [copy this one into it](https://docs.github.com/en/repositories/creating-and-managing-repositories/duplicating-a-repository) from the address under the Code button of this repository's page, and [clone](https://docs.github.com/en/repositories/creating-and-managing-repositories/cloning-a-repository) your copy. Run every command in that clone.

Check that the Region holds neither `SocMcpData` nor `SocMcpService`. In an empty Region this command prints nothing. If it lists either, read [`SocMcpData` or `SocMcpService` already exists](TROUBLESHOOTING.md#socmcpdata-or-socmcpservice-already-exists) first:

```bash
aws cloudformation list-stacks --query "StackSummaries[?StackStatus!='DELETE_COMPLETE'].[StackName,StackStatus,CreationTime]" --output table
```

1. Set the four settings at the start of `context` in `cdk.json`. For the first deploy with the sample documents, keep them as shipped:

   ```json
   "snapshot_id": "example",
   "protect": false,
   "client_role_arn": "",
   "knowledge_base_id": "",
   ```

   | Setting             | Meaning                                                                                                                                                                                                                   |
   | ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
   | `snapshot_id`       | The document set the server searches. You name it when you build documents: 1 to 64 letters, digits, `.`, `_` or `-`, starting with a letter or digit. `example` is the four sample passages in `examples/chunks.jsonl`.  |
   | `protect`           | `true` keeps `SocMcpData` and your documents when you run `make destroy`: it turns on the stack's [termination protection](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/using-cfn-protect-stacks.html). |
   | `client_role_arn`   | An IAM role that may call the server, or `""`. See [Who can call](#who-can-call).                                                                                                                                         |
   | `knowledge_base_id` | Empty until step 4.                                                                                                                                                                                                       |

2. [Bootstrap](https://docs.aws.amazon.com/cdk/v2/guide/bootstrapping.html) CDK. This creates the `CDKToolkit` stack, which all CDK apps of the account and Region share. If the list above already shows it, read [`CDKToolkit` existed before step 2](TROUBLESHOOTING.md#cdktoolkit-existed-before-step-2) first.

   ```bash
   make bootstrap
   ```

   It ends with `Environment aws://<account>/<region> bootstrapped.`

3. Create the document bucket, the vector index and the Knowledge Base. CDK lists the IAM changes, or every change when IAM does not change, and asks `Do you wish to deploy these changes? (y/n)`. Answer `y`.

   ```bash
   make deploy-data
   ```

   It ends with the outputs of `SocMcpData`: `BucketName`, `DataSourceId`, `KnowledgeBaseId`, `SnapshotId` and the `ExportsOutput` lines that `SocMcpService` imports. To see them again later, run this. With `SocMcpService` in place of `SocMcpData`, it shows the outputs of step 7.

   ```bash
   aws cloudformation describe-stacks --stack-name SocMcpData --query "Stacks[0].Outputs[].[OutputKey,OutputValue]" --output table
   ```

4. Copy `KnowledgeBaseId` into `knowledge_base_id` in `cdk.json` and deploy again. Bedrock reads your documents through a role. Until the stack knows the ID, the role's [trust policy](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-permissions.html) lets any Knowledge Base of the account and Region use it; this pass limits it to yours.

   ```bash
   make deploy-data
   ```

   CDK shows the trust policy changing from `knowledge-base/*` to `knowledge-base/<your ID>`. Answer `y`.

Every deploy makes the stacks match the clone it runs in, so a clone without a teammate's change takes that change back. Keep `cdk.json` committed in your private copy and deploy only from an up-to-date clone of it.

Before you deploy new code, or deploy from another clone, run `make diff`. It prints what a deploy would change and changes nothing. When IAM changes, CDK's question shows only the IAM changes, so `make diff` is where you see the rest. Watch for two things:

- A `[-]`, `replace` or `may be replaced` on `SocMcpData/Documents`, `SocMcpData/VectorIndex` or `SocMcpData/KnowledgeBase` can mean loading your documents again.
- `make diff` does not show termination protection. A deploy sets it to the value of `protect` before CDK asks, so answering `n` does not undo it. Set `protect` back to its previous value and run `make deploy-data` again.

If a step fails, see [Deploy](TROUBLESHOOTING.md#deploy) in TROUBLESHOOTING.md.

## Build and load documents

5. Build the snapshot `example`. The script checks the whole file before it writes the passages and a manifest to `build/documents/`. It prints nothing when it succeeds.

   ```bash
   uv run python scripts/build_documents.py --chunks examples/chunks.jsonl --snapshot-id example --out build/documents
   ```

6. Load it. The script reads the bucket, the Knowledge Base and the snapshot name from the outputs of `SocMcpData`, so the stack comes first. It copies the passages into the bucket and starts an [ingestion job](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-data-source-sync-ingest.html) that turns them into vectors. It checks the job every 30 seconds for up to an hour; 7115 passages took 29 minutes in my run that started on 19 December 2026.

   ```bash
   scripts/load-documents.sh SocMcpData build/documents
   ```

   It ends with `published snapshot example: ingestion job <id> is COMPLETE with no failed documents, and 4 documents of the snapshot are indexed in the knowledge base`. Each passage is one document of the Knowledge Base, so for your own snapshot the count equals the passages in your file. For a few minutes after that, searches [can miss new passages](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-data-source-sync-ingest.html).

7. Deploy the server. It takes about five minutes: AgentCore starts the server and [keeps a snapshot of it](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-v2-optimize.html) to open sessions from. CDK reported 285 seconds in my run of 24 December 2026. CDK asks the same question; answer `y`.

   ```bash
   make deploy-service
   ```

   It ends with `RuntimeArn` for the example client, `RuntimeUrl` for an assistant and `RuntimeLogGroup`, the server log. Go on with step 8 in [Call](#call), then come back for your own documents below.

If a step fails, see [Build and load documents](TROUBLESHOOTING.md#build-and-load-documents) in TROUBLESHOOTING.md.

Your own documents go into a [JSON Lines](https://jsonlines.org) file, one passage per line, with six fields, as in `examples/chunks.jsonl`:

| Field         | Content                                                                      |
| ------------- | ---------------------------------------------------------------------------- |
| `source`      | `wazuh-docs`, `mitre`, `misp` or `playbook`; the build refuses any other     |
| `doc_id`      | The document to cite, returned as `source_reference`                         |
| `chunk_key`   | A key unique in the file, returned as `chunk_id`                             |
| `version`     | The version of the source, for example `4.14`                                |
| `text`        | The passage, best kept to 2000 characters; the build refuses more than 50000 |
| `text_sha256` | The SHA-256 of `text` in UTF-8, as lowercase hex                             |

Converting your sources is up to you, because each has its own format and license. The [Wazuh documentation](https://github.com/wazuh/wazuh-documentation) is reStructuredText, [ATT&CK](https://github.com/mitre-attack/attack-stix-data) is STIX JSON, and MISP exports events [through its API](https://www.circl.lu/doc/misp/automation/). Load a MISP event only if everyone who can read the passages may see it; [Who can call](#who-can-call) says who that is.

For text files, `examples/split_documents.py` writes the lines for you. Give it all files of one source in one run. It cuts each file into passages of up to 2000 characters. The `doc_id` of a passage is the file's path below the deepest folder that all the given files share, so `~/soc-docs/playbooks/sshd.md` becomes `sshd.md`. The pattern `~/soc-docs/playbooks/*.md` below takes only the files directly in that folder, and files in its subfolders are left out without a message; `~/soc-docs/playbooks/**/*.md` takes them too, in Zsh as it is and in Bash 4 or later after `shopt -s globstar`. Join the outputs of different sources with `cat`:

```bash
uv run python examples/split_documents.py --source playbook --version 2026-12 --out build/playbook.jsonl ~/soc-docs/playbooks/*.md
uv run python examples/split_documents.py --source wazuh-docs --version 4.14 --out build/wazuh.jsonl ~/soc-docs/wazuh/*.txt
cat build/playbook.jsonl build/wazuh.jsonl > build/all.jsonl
```

A published snapshot is never loaded again. Your own documents, and every later change, go into a new snapshot that holds all the passages the server should search. To switch to it, with your file in place of `new.jsonl` and your name in place of `2027-01`:

1. Build it. A bad file stops the build before anything in AWS changes.

   ```bash
   uv run python scripts/build_documents.py --chunks new.jsonl --snapshot-id 2027-01 --out build/documents
   ```

2. Set `snapshot_id` to `2027-01`, run `make diff`, then `make deploy-data`, so that the load script reads the new name.
3. Run `scripts/load-documents.sh SocMcpData build/documents`. The server still answers from the old snapshot.
4. Run `make deploy-service`. A new session searches `2027-01`. A session opened before keeps the old snapshot while its microVM runs. AgentCore [stops a session's microVM](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-lifecycle-settings.html) 15 minutes after the session's last request or 8 hours after the microVM started. Restart Claude Code to get a new session.

While the files of the old snapshot are in the bucket, you can go back to it: set its name in `snapshot_id`, run `make diff`, then `make deploy-data` and `make deploy-service`.

To delete the old snapshot, wait 8 hours after `make deploy-service`; by then every microVM started before it has stopped. Check that step 8 reports the new `snapshot_id`, then run these with the old name in place of `<old>`. Its vectors leave the index at the next load, which [syncs](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-data-source-sync-ingest.html) the index with the bucket.

```bash
aws s3 rm s3://<BucketName>/documents/<old>/ --recursive
aws s3 rm s3://<BucketName>/manifests/<old>.json
```

## Call

8. Ask a question with the example client and the `RuntimeArn` of step 7. The client signs the request with your AWS CLI sign-in.

   ```bash
   uv run python examples/call.py --runtime-arn <RuntimeArn> "How do I revert sshd_config after an unexpected change?"
   ```

   The first line is the answer of `get_corpus_status`, with `"snapshot_id": "example"` and `"chunk_count": 4`. The passages of `search_soc` follow, best first, each with `text`, `score`, `chunk_id`, `source_reference` and `source_type`. The first is `playbook-sshd-0001`.

A question has 3 to 1000 characters, not counting whitespace at its ends. `--max-results` asks for 1 to 20 passages, 5 by default. `--source-type`, given once per source, limits the search to `wazuh-docs`, `mitre`, `misp` or `playbook`.

To use the server from [Claude Code](https://code.claude.com/docs/en/mcp), put your Region and the `RuntimeUrl` of step 7 into this command and run it in the clone. With a named profile, put `--profile <name>` before `--region`; the proxy then signs with that profile wherever Claude Code starts. For the server in every directory, not only in this clone, put `--scope user` right after `claude mcp add`. Claude Code sends the passages it receives to its model provider; see [Who can call](#who-can-call).

```bash
claude mcp add soc-mcp -- sh -c 'id=$(uuidgen) && exec uvx mcp-proxy-for-aws-cli@2.0.1 --region <region> --header "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id=$id" "<RuntimeUrl>"'
```

`claude mcp list` then shows `soc-mcp` as `Connected`. To change the command, run `claude mcp remove soc-mcp` and add it again.

The command runs AWS's [MCP proxy](https://github.com/aws/mcp-proxy-for-aws), which signs each request with your AWS CLI sign-in. `uuidgen` gives each connection its own session ID, and AgentCore sends all requests with one ID to one session. Without the ID, [every request starts a new microVM](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-mcp.html).

Claude Code connects each time it starts, and `claude mcp list` connects to check the server. So each start and each check opens a session, billed as [Cost](#cost) describes. With `--scope user`, that is every start of Claude Code in any directory.

If a call fails, see [Call](TROUBLESHOOTING.md#call) in TROUBLESHOOTING.md.

## Who can call

A caller needs `bedrock-agentcore:InvokeAgentRuntime` on the server. An administrator has it. Anyone else gets it in one of two ways:

- Set `client_role_arn` to an [IAM role](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_create_for-user.html) of this account, then run `make diff` and `make deploy-service`; the stack grants the role the right. The role's trust policy says who may assume it. If it names the whole account rather than the callers, each caller also needs [`sts:AssumeRole`](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_use_permissions-to-switch.html) on the role.
- Attach this policy to the caller's user or role as an [inline policy](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_manage-attach-detach.html) named `soc-mcp-caller`, or in IAM Identity Center to a [permission set](https://docs.aws.amazon.com/singlesignon/latest/userguide/howtocreatepermissionset.html) named `soc-mcp-callers` that you [assign](https://docs.aws.amazon.com/singlesignon/latest/userguide/assignusers.html) to the callers in this account:

  ```json
  {
    "Version": "2012-10-17",
    "Statement": [
      {
        "Effect": "Allow",
        "Action": "bedrock-agentcore:InvokeAgentRuntime",
        "Resource": ["<RuntimeArn>", "<RuntimeArn>/*"]
      }
    ]
  }
  ```

People who sign in through IAM Identity Center take the second way. Identity Center makes their roles, whose names start with `AWSReservedSSO_`, and IAM [refuses changes](https://docs.aws.amazon.com/singlesignon/latest/userguide/troubleshooting.html) to them, so `client_role_arn` must not name one.

Give callers the address: the `RuntimeArn` for the example client, or the `RuntimeUrl` and the Region for Claude Code. Each caller needs the AWS CLI, signed in, and uv. The example client also needs a clone of this repository or of your private copy, and Claude Code needs `uuidgen`. Without a clone, a caller adds the server with `--scope user`.

A caller signs in with a profile of their own. For the role of `client_role_arn`, that is a profile [with `role_arn`](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-role.html). For the permission set, it is the profile that [`aws configure sso`](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sso.html) makes. For an inline policy on their own user or role, it is the profile they already use. They put `AWS_PROFILE=<profile>` before the example command, or `--profile <profile>` before `--region` in the Claude Code command.

The server is not the only way to the passages. `bedrock:Retrieve` on the Knowledge Base, `s3:GetObject` on the document bucket and `s3vectors:GetVectors`, `s3vectors:ListVectors` or `s3vectors:QueryVectors` on the vector index give them too. The vector bucket has no policy of its own, so anyone whose IAM policy allows these actions on all resources can read it, and `ReadOnlyAccess` is such a policy.

A loader decides what the server answers. A loader needs a clone of this repository or of your private copy, uv and the AWS CLI with the Region of the deployment.

Attach this policy the same way, named `soc-mcp-loader`, or `soc-mcp-loaders` as a permission set, with your values in place of each `<...>`. It covers the build, the load and deleting an old snapshot. It does not cover step 8: a loader who checks the result that way also needs the caller policy. Deploys need an administrator.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": "cloudformation:DescribeStacks",
      "Resource": "arn:aws:cloudformation:<region>:<account>:stack/SocMcpData/*"
    },
    {
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::<BucketName>"
    },
    {
      "Effect": "Allow",
      "Action": ["s3:PutObject", "s3:DeleteObject"],
      "Resource": "arn:aws:s3:::<BucketName>/*"
    },
    {
      "Effect": "Allow",
      "Action": [
        "bedrock:ListIngestionJobs",
        "bedrock:StartIngestionJob",
        "bedrock:GetIngestionJob",
        "bedrock:ListKnowledgeBaseDocuments"
      ],
      "Resource": "arn:aws:bedrock:<region>:<account>:knowledge-base/<KnowledgeBaseId>"
    }
  ]
}
```

An assistant sends every passage it receives to its model provider, so connect only an assistant whose provider may see your documents.

## Cost

You pay for sessions, embeddings, storage and logs. The prices below are those of `us-west-2` on 1 December 2026; the linked pages have the current ones.

- [AgentCore Runtime](https://aws.amazon.com/bedrock/agentcore/pricing/): $0.1276 per vCPU-hour and $0.0169 per GB-hour, billed per second from the start of a session until it ends, 15 minutes after its last request. The cost follows sessions, not questions: in my run of 24 December 2026, 23 sessions cost $0.14.
- [Bedrock](https://aws.amazon.com/bedrock/pricing/): $0.02 per million [tokens](https://docs.aws.amazon.com/bedrock/latest/userguide/key-definitions.html) to turn each loaded passage and each question into a vector. The Knowledge Base itself costs nothing with S3 Vectors.
- [S3](https://aws.amazon.com/s3/pricing/): $0.023 per GB-month for the documents and for the 27 MB server package, of which the CDK bucket and AgentCore keep one copy each.
- [S3 Vectors](https://aws.amazon.com/s3/pricing/): $0.06 per GB-month for the vectors and $0.20 per GB written, with at least 128 KB counted per request. Queries cost $0.0025 per 1000 and $0.004 per TB processed, the latter at the rate for the first 100 thousand vectors. Data that a query returns beyond its first 512 KB costs $0.01 per GB.
- [CloudWatch](https://aws.amazon.com/cloudwatch/pricing/): $0.50 per GB of logs received and $0.03 per GB-month kept.

With no session open, you pay only for storage, a little over a tenth of a cent a month for the samples.

[Cost Explorer](https://docs.aws.amazon.com/cost-management/latest/userguide/ce-exploring-data.html) shows the cost per service from about 24 hours after you first open it. An IAM identity sees it only after the root user [allows IAM access to billing](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/control-access-billing.html). Its console is free, and each request to its API [costs $0.01](https://aws.amazon.com/aws-cost-management/aws-cost-explorer/pricing/). The stacks set no cost allocation tags, so only in an account of its own does Cost Explorer show the cost of this deployment alone.

## Removal

Run these in a shell with the profile and Region of the deployment.

```bash
make destroy
```

CDK asks `Are you sure you want to delete: ...`. After `y` it deletes `SocMcpService`, then `SocMcpData` with the documents, the vectors and the Knowledge Base. The order matters: CloudFormation does not delete `SocMcpData` while `SocMcpService` [imports its outputs](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/using-cfn-stack-exports.html). With `protect` set to `true` it stops at `SocMcpData`; set `protect` to `false`, run `make deploy-data`, then `make destroy` again.

AgentCore and the bucket cleanup function write to log groups that no stack owns, so they stay. List them, then delete each by name:

```bash
aws logs describe-log-groups --log-group-name-prefix /aws/bedrock-agentcore/runtimes/SocMcpService- --query "logGroups[].logGroupName"
aws logs describe-log-groups --log-group-name-prefix /aws/lambda/SocMcpData- --query "logGroups[].logGroupName"
aws logs delete-log-group --log-group-name <name>
```

`make gc` deletes the files in the CDK bucket that no stack uses and that are older than a day, those of other CDK apps included. This command lists the CDK stacks left in the account and Region and must print `[]`. If it lists one, ask its owner before you run `make gc`, or skip it:

```bash
aws cloudformation describe-stacks --query "Stacks[?StackStatus!='DELETE_COMPLETE' && Parameters[?ParameterKey=='BootstrapVersion']].StackName" --output json
```

```bash
make gc
```

It asks `Delete this batch? ([y]es/[n]o/[a]ll)` before each batch. Answer `y` for each, or `a` once for all of them; `n` stops it. Last, run `claude mcp remove soc-mcp` in the clone.

If a step fails, see [Removal](TROUBLESHOOTING.md#removal) in TROUBLESHOOTING.md.

What remains, and how to remove it:

- With `protect` set to `true`, `SocMcpData` stays with your documents, the vectors and the Knowledge Base until you set `protect` to `false` and run `make deploy-data` and `make destroy` again. While it is there, `aws cloudformation describe-stacks --stack-name SocMcpData` shows it, and [`make destroy` stops at `SocMcpData`](TROUBLESHOOTING.md#make-destroy-stops-at-socmcpdata) in TROUBLESHOOTING.md says what to do.
- CDK files younger than a day. A day after your last deploy, and before you delete `CDKToolkit`, run the `describe-stacks` command above again and then `make gc`, under the same rule. Deleted files stay as old versions for 30 days, as the [bootstrap template](https://github.com/aws/aws-cdk-cli/blob/aws-cdk%40v2.1151.0/packages/aws-cdk/lib/api/bootstrap/bootstrap-template.yaml#L235-L247) sets.
- The `CDKToolkit` stack, shared by every CDK app in the account and Region. `aws cloudformation describe-stacks --stack-name CDKToolkit --query "Stacks[0].CreationTime"` shows when it was made. Delete it only if your step 2 made it and nothing else uses it, as [Delete `CDKToolkit`](TROUBLESHOOTING.md#delete-cdktoolkit) describes.
- The [service-linked role](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/service-linked-roles.html) `AWSServiceRoleForBedrockAgentCoreRuntimeIdentity`, which every runtime of the account shares and which costs nothing. `aws iam delete-service-linked-role --role-name AWSServiceRoleForBedrockAgentCoreRuntimeIdentity` asks IAM to delete it and prints a `DeletionTaskId`. `aws iam get-service-linked-role-deletion-status --deletion-task-id <DeletionTaskId>` then shows `SUCCEEDED`, or `FAILED` with the reason, usually the resources that still use the role. `NOT_STARTED` and `IN_PROGRESS` mean that IAM is not done yet; ask again later.
- What you made by hand for [Who can call](#who-can-call), what callers and loaders set up on their computers, and the [alarm](TROUBLESHOOTING.md#get-an-alarm-when-the-server-fails) if you made one. [Remove what you created by hand](TROUBLESHOOTING.md#remove-what-you-created-by-hand) in TROUBLESHOOTING.md lists them with their commands.
- Your private copy of the repository. Its `cdk.json` holds your account ID if you set `client_role_arn`, and the ID of the Knowledge Base that `make destroy` deleted. [Delete it](https://docs.github.com/en/repositories/creating-and-managing-repositories/deleting-a-repository), or keep it for the next deployment with the settings reset as the last line says.
- On your computer, the clone with `build/` and `cdk.out/`. After the second `make gc`, run `make clean`, then delete the clone. Python 3.13 (`uv python uninstall 3.13`), uv's cache (`uv cache clean`), the CDK CLI in `~/.npm/_npx` and CDK's files in `~/.cdk` serve other projects too, and so does the package cache of jsii, the bridge between the Python app and CDK, in `~/Library/Caches/com.amazonaws.jsii` on macOS or `~/.cache/aws/jsii` on Linux; remove them only if nothing else uses them, the folders with `rm -r <folder>`, for the CDK CLI the folder of each file that `grep -l '"aws-cdk"' ~/.npm/_npx/*/package.json` prints. Last, because the AWS commands above need it, your AWS CLI profile, which `aws configure list` shows with its Region. Delete the `region` line in `~/.aws/config` if you set it only for this deployment. If you made the profile only for this deployment, sign out first, with `aws sso logout` for IAM Identity Center, which signs out every IAM Identity Center profile, or `aws logout` for a console sign-in, then delete the profile's section in `~/.aws/config`, its section in `~/.aws/credentials` if it keeps access keys there, and the `sso-session` section that it names unless another profile names it too.

Before you deploy again from your private copy, set `snapshot_id` back to `example` and `knowledge_base_id` to `""`: the old ID names the Knowledge Base that `make destroy` deleted. If you deleted the role of `client_role_arn`, set that to `""` too.
