import json
import sys

args = json.load(sys.stdin)
payload = args.get('payload', {})
print(json.dumps(sorted(payload.keys())))
