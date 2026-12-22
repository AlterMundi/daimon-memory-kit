"""A user service manager for tests, answering the three busctl calls dmk_release makes.

FAKE_SYSTEMD names a JSON file {"units": {name: [argv, ...]}, "unreachable": bool}. Each argv is
a unit's effective ExecStart as systemd reports it: drop-ins applied and specifiers such as %h
already expanded. That representation is what the discovery reads, never unit files.
"""
import json
import os
import sys

config = json.load(open(os.environ['FAKE_SYSTEMD']))
if config.get('unreachable'):
    sys.exit('Failed to connect to bus: No medium found')


def path(name):
    return '/org/freedesktop/systemd1/unit/' + ''.join(c if c.isalnum() else f'_{ord(c):02x}' for c in name)


units = config['units']
args = sys.argv[sys.argv.index('--json=short') + 1:]
if args[0] == 'call' and args[4] == 'ListUnitsByPatterns':
    data = [[[n, '', 'loaded', 'inactive', 'dead', '', path(n), 0, '', '/'] for n in units]]
elif args[0] == 'call' and args[4] == 'ListUnitFilesByPatterns':
    data = [[[f'/fixture/systemd/user/{n}', 'enabled'] for n in [*units, 'template@.service']]]
elif args[0] == 'get-property':
    name = next((n for n in units if path(n) == args[2]), None)
    data = [[argv[0], argv, False, 0, 0, 0, 0, 0, 0, 0] for argv in units.get(name, [])]
else:
    sys.exit(f'unexpected call {args}')
print(json.dumps(dict(type='a(sasbttttuii)', data=data)))
