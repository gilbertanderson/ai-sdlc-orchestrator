#!/usr/bin/env bash
# Creates the AWS role that PreReviewer's "Record a Claude run" workflow (provider bedrock) uses.
# Run in AWS CloudShell (us-east-1) while signed in as an admin or the root user:
#   bash setup-bedrock-role.sh
set -euo pipefail

echo "Downloading the role template..."
curl -sSfO https://raw.githubusercontent.com/gilbertanderson/ai-sdlc-orchestrator/main/infra/bedrock-github-oidc.yaml

echo "Checking for an existing GitHub sign-in provider..."
P=$(aws iam list-open-id-connect-providers \
  --query "OpenIDConnectProviderList[?ends_with(Arn,'token.actions.githubusercontent.com')]|[0].Arn" \
  --output text)
# If this stack created that provider, keep letting the stack manage it; passing it
# in as "existing" would make CloudFormation delete it.
OWN=$(aws cloudformation describe-stack-resources --region us-east-1 --stack-name prereviewer-github-bedrock \
  --logical-resource-id GitHubProvider --query "StackResources[0].PhysicalResourceId" --output text 2>/dev/null || true)
if [ "$P" = "$OWN" ] || [ "$P" = "None" ]; then P=""; fi

echo "Creating the role (about a minute)..."
aws cloudformation deploy \
  --region us-east-1 \
  --stack-name prereviewer-github-bedrock \
  --template-file bedrock-github-oidc.yaml \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides ExistingProviderArn="$P"

echo
echo "Done. Role ARN:"
aws cloudformation describe-stacks \
  --region us-east-1 \
  --stack-name prereviewer-github-bedrock \
  --query "Stacks[0].Outputs[0].OutputValue" \
  --output text
