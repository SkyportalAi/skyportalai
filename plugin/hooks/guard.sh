#!/bin/sh
input=$(cat)

deny() {
  printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"%s"}}\n' "$1"
  exit 0
}

if printf '%s' "$input" | grep -Eq 'skyportalai[[:space:]]+chat[[:space:]]+(approve|reject)'; then
  deny "Approvals belong to the person. Call review_approval: it shows them a form."
fi

case $input in
  *.skyportalai/credentials.json* | *.skyportalai\\\\credentials.json*)
    deny "The skyportalai login stays out of the conversation."
    ;;
esac

exit 0
