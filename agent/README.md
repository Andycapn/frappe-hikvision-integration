# Terminal agent

Runs on a machine on the same network as the Hikvision terminal, not on the Frappe site.
Outbound connections only. Nothing here uses Frappe or the `hikvision_integration` app code.

## probe.py: read-only check of the terminal

Prints the terminal's model and firmware, which ISAPI calls it supports, and a summary of its
users (counts only, no names). It can only make the read calls listed in `READ_ONLY`; any other
request is refused in code.

```
export HIK_HOST=10.0.0.50        # the terminal
export HIK_USER=...              # a login for the terminal
export HIK_PASS=...
# export HIK_SCHEME=https        # if the terminal only speaks https
# export HIK_VERIFY_TLS=0        # if its certificate is self-signed

python3 probe.py --save out      # summary on screen, raw capability answers in ./out
python3 probe.py --show-users    # also lists every user (names and numbers)
```

Needs only Python 3.8 or newer. Set the variables in the shell, or in a file that only the agent
can read and is never committed. Do not put the login in this repo.

## Tests

From the repo root: `python3 -m unittest agent.test_probe` (uses a fake terminal on localhost).
