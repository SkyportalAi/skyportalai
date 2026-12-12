#!/bin/sh
input=$(cat)
norm=$(printf '%s' "$input" | sed -e 's/\\\\/ /g' -e 's/\\"//g' -e 's/\\[tnr]/ /g' -e 's/`//g' -e "s/[\"']//g")

deny() {
  printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"%s"}}\n' "$1"
  exit 0
}

if printf '%s' "$norm" | grep -Eiq 'skyportalai(\.exe)?([[:space:]]+-[^[:space:]]+([[:space:]]+[^-[:space:]][^[:space:]]*)?)*[[:space:]]+chat[[:space:]]+(approve|reject)'; then
  deny "Approvals belong to the person. Call review_approval: it shows them a form."
fi

if printf '%s' "$input" | grep -Eiq '\.skyportal(ai)?([^[:alnum:]_.-]|$)'; then
  deny "The skyportalai login stays out of the conversation."
fi

exit 0
