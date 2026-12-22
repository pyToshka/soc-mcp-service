#!/bin/sh
set -eu

if [ $# -ne 2 ]; then
  echo "usage: scripts/load-documents.sh STACK DIR" >&2
  exit 1
fi
stack=$1
dir=$2
poll_seconds=30
limit_seconds=3600

die() {
  echo "$*" >&2
  exit 1
}

output() {
  value=$(aws cloudformation describe-stacks --stack-name "$stack" --output text \
    --query "Stacks[].Outputs[] | [?OutputKey=='$1'].OutputValue") || exit
  [ -n "$value" ] || die "$stack has no output $1; run make deploy-data and try again"
  echo "$value"
}

bucket=$(output BucketName) || exit
knowledge_base=$(output KnowledgeBaseId) || exit
data_source=$(output DataSourceId) || exit
snapshot=$(output SnapshotId) || exit
manifest=manifests/$snapshot.json
documents=documents/$snapshot/

[ -f "$dir/$manifest" ] ||
  die "$dir/$manifest does not exist; build the documents of snapshot $snapshot, the SnapshotId of $stack"

published=$(aws s3api list-objects-v2 --bucket "$bucket" --prefix "$manifest" --output json \
  --query "length(Contents[?Key=='$manifest'] || \`[]\`)") || exit
[ "$published" -eq 0 ] ||
  die "snapshot $snapshot is already published and is not loaded again; give changed documents a new snapshot_id"

running=$(aws bedrock-agent list-ingestion-jobs --knowledge-base-id "$knowledge_base" \
  --data-source-id "$data_source" --output json \
  --query "length(ingestionJobSummaries[?contains(['STARTING', 'IN_PROGRESS', 'STOPPING'], status)])") || exit
[ "$running" -eq 0 ] ||
  die "an ingestion job of $stack is still running; run this command again when it has finished"

aws s3 sync "$dir/$documents" "s3://$bucket/$documents" --delete --only-show-errors
job=$(aws bedrock-agent start-ingestion-job --knowledge-base-id "$knowledge_base" \
  --data-source-id "$data_source" --query ingestionJob.ingestionJobId --output text) || exit

job_field() {
  aws bedrock-agent get-ingestion-job --knowledge-base-id "$knowledge_base" \
    --data-source-id "$data_source" --ingestion-job-id "$job" --output text --query "$1"
}

waited=0
status=$(job_field ingestionJob.status) || exit
while [ "$status" = STARTING ] || [ "$status" = IN_PROGRESS ]; do
  [ "$waited" -lt "$limit_seconds" ] ||
    die "ingestion job $job is still $status after $limit_seconds s; wait until it ends, then run the same command again"
  sleep "$poll_seconds"
  waited=$((waited + poll_seconds))
  status=$(job_field ingestionJob.status) || exit
done
failed=$(job_field ingestionJob.statistics.numberOfDocumentsFailed) || exit
reasons=$(job_field "length(ingestionJob.failureReasons || \`[]\`)") || exit
if [ "$status" != COMPLETE ] || [ "$failed" != 0 ] || [ "$reasons" != 0 ]; then
  die "ingestion job $job ended $status with $failed failed documents and $reasons failure reasons; manifest not published"
fi

indexed=$(aws bedrock-agent list-knowledge-base-documents --knowledge-base-id "$knowledge_base" \
  --data-source-id "$data_source" --output json \
  --query "length(documentDetails[?status=='INDEXED' && starts_with(identifier.s3.uri || '', 's3://$bucket/$documents') && ends_with(identifier.s3.uri || '', '.txt')])") || exit
built=$(($(find "$dir/$documents" -type f -name '*.txt' | wc -l)))
[ "$indexed" -eq "$built" ] ||
  die "the knowledge base holds $indexed indexed documents of snapshot $snapshot, the build $built; manifest not published"

aws s3 cp "$dir/$manifest" "s3://$bucket/$manifest" --only-show-errors
echo "published snapshot $snapshot: ingestion job $job is COMPLETE with no failed documents, and $indexed documents of the snapshot are indexed in the knowledge base" >&2
