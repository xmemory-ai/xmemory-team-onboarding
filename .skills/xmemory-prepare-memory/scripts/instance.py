#!/usr/bin/env python3
"""Validate a step 2 run's schema, then create and seed xmemory instances from it through xmemcli.

Every command takes the step 2 run directory and records what it did in RUN_DIR/instance.json, so the page, the
validation notes and a later rerun all see the same history: each schema validation (with a snapshot of the schema
that was checked), each instance created, each batch sent and each read probe.

  origin       the origin this run would use and where it comes from; records nothing
  check        xmemcli runs, the origin it will talk to, and whose key it holds; records the origin for the run
  validate     xmd validate RUN_DIR/xmd-schema.yml; every attempt is kept under schema-iterations/
  batch FILE   split a JSON array of structured mutations into seed/NN-*.json, objects before relations, 50 a write
  create       instance create from the validated schema, as the trial or the final instance
  seed         send the seed batches to that instance, one write each, resuming after the last batch sent
  probe Q ...  read from that instance and keep the answers
  delete-trial delete the trial instance this run created (xmemcli asks a person at a terminal to confirm)
  status       print instance.json

The final instance is created only from a schema whose trial instance took every batch and answered a probe; that
trial is the test. The origin, first that applies:
  --api-url         the origin the maintainer confirmed when step 2 started;
                    `check --api-url` records it in instance.json, and every later command of the run uses it
  the recorded one  the api_url in instance.json
  XMEM_API_URL      then the .xmemrc.json origin xmemcli signed in to, then xmemory-deployment.json's api_url,
                    then https://api.xmemory.ai (see xmemory_origin.py beside this script)
  XMEM_API_KEY      API key (default: the .xmemrc.json credential)
  XMEMCLI           the command to run (default: uvx xmemcli@latest)
Nothing here stores or prints a credential.
"""
import argparse
import datetime
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import xmemory_origin  # noqa: E402  (beside this script)

BATCH_SIZE = 50
STATE_FILE = 'instance.json'
ROLES = ('trial', 'final')


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def load_state(run_dir):
    path = Path(run_dir) / STATE_FILE
    try:
        state = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        state = {}
    state.setdefault('validations', [])
    state.setdefault('instances', {})
    return state


def save_state(run_dir, state):
    path = Path(run_dir) / STATE_FILE
    temporary = path.with_name('.' + path.name + '.tmp')
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(temporary, path)


def schema_digest(run_dir):
    schema = Path(run_dir) / 'xmd-schema.yml'
    if not schema.exists():
        raise SystemExit(f'no schema at {schema}; write xmd-schema.yml first')
    return hashlib.sha256(schema.read_bytes()).hexdigest()


def find(document, key):
    """The first value under key anywhere in a JSON document (xmemcli wraps payloads in an envelope)."""
    if isinstance(document, dict):
        if key in document:
            return document[key]
        values = document.values()
    elif isinstance(document, list):
        values = document
    else:
        return None
    for value in values:
        found = find(value, key)
        if found is not None:
            return found
    return None


class Cli:
    """xmemcli with --json and the origin settled once."""

    def __init__(self, args):
        self.command = shlex.split(args.xmemcli)
        explicit = xmemory_origin.normalize(args.api_url) if args.api_url else None
        if args.api_url and not explicit:
            raise SystemExit(f'--api-url {args.api_url!r} is not an http(s) URL')
        recorded = xmemory_origin.normalize(load_state(args.run_dir).get('api_url')) if Path(args.run_dir).is_dir() else None
        if explicit:
            self.api_url, self.origin_source = explicit, '--api-url'
        elif recorded:
            self.api_url, self.origin_source = recorded, 'instance.json'
        else:
            found = xmemory_origin.suggest(Path.cwd())
            self.api_url, self.origin_source = found['api_url'], found['source']

    def argv(self, *words, instance=None):
        argv = self.command + ['--json']
        if self.api_url:
            argv += ['--api-url', self.api_url]
        if instance:
            argv += ['--instance-id', instance]
        return argv + list(words)

    def run(self, *words, instance=None, check=True):
        argv = self.argv(*words, instance=instance)
        try:
            result = subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        except FileNotFoundError:
            raise SystemExit(f'cannot run {shlex.join(self.command)}; install uv (https://docs.astral.sh/uv/) so `uvx xmemcli@latest` works, or set XMEMCLI')
        output = (result.stdout or '').strip()
        try:
            document = json.loads(output) if output else None
        except ValueError:
            document = None
        if check and result.returncode != 0:
            sys.stderr.write((result.stderr or '') + (result.stdout or ''))
            raise SystemExit(result.returncode or 1)
        return result.returncode, document, output, (result.stderr or '').strip()


def not_logged_in(text):
    lowered = text.lower()
    return 'not logged in' in lowered or 'no api key' in lowered or 'auth login' in lowered


def login_hint(api_url):
    """The sign-in the maintainer runs themselves; it records api_url in the workspace's .xmemrc.json."""
    argv = ['uvx', 'xmemcli@latest', '--api-url', api_url, 'auth', 'login']
    console = os.environ.get('XMEM_CONSOLE_URL') or xmemory_origin.console_for(Path.cwd(), api_url)
    if console:
        argv += ['--console-url', console]
    return shlex.join(argv)


def command_check(args, cli):
    code, version, _, error = cli.run('version', check=False)
    if code != 0:
        print(error or 'xmemcli did not run', file=sys.stderr)
        raise SystemExit(f'cannot run {shlex.join(cli.command)} version; install uv (https://docs.astral.sh/uv/) or set XMEMCLI')
    code, whoami, output, error = cli.run('auth', 'status', check=False)
    # A missing key still exits 0 with authenticated: false, so the answer is read, not the exit status.
    signed_in = code == 0 and find(whoami, 'authenticated') is True
    report = {'xmemcli': find(version, 'version'), 'command': shlex.join(cli.command), 'api_url': cli.api_url, 'origin_from': cli.origin_source,
              'signed_in': signed_in}
    if signed_in:
        report['who'] = {k: find(whoami, k) for k in ('email', 'key_prefix') if find(whoami, k) is not None}
    else:
        report['problem'] = ('no key: xmemcli is not signed in' if find(whoami, 'logged_in') is False else
                             'the key was refused' if find(whoami, 'logged_in') is True else
                             find(whoami, 'error') or ((error or output).strip().splitlines() or ['auth status failed'])[-1])
        report['login'] = login_hint(cli.api_url)
    state = load_state(args.run_dir)
    state['xmemcli'] = report['xmemcli']
    state['api_url'] = cli.api_url
    save_state(args.run_dir, state)
    print(json.dumps(report, indent=2))
    return 0 if signed_in else 4


def command_validate(args, cli):
    run_dir = Path(args.run_dir)
    digest = schema_digest(run_dir)
    state = load_state(run_dir)
    number = len(state['validations']) + 1
    snapshots = run_dir / 'schema-iterations'
    snapshots.mkdir(exist_ok=True)
    snapshot = snapshots / f'{number:02d}.yml'
    shutil.copyfile(run_dir / 'xmd-schema.yml', snapshot)
    code, document, output, error = cli.run('xmd', 'validate', str(run_dir / 'xmd-schema.yml'), check=False)
    text = output or error
    record = {'n': number, 'at': now(), 'schema_sha256': digest, 'snapshot': str(snapshot.relative_to(run_dir)),
              'ok': code == 0, 'exit': code, 'output': text[-4000:]}
    if code != 0 and not_logged_in(text):
        record['not_logged_in'] = True
    state['validations'].append(record)
    save_state(run_dir, state)
    print(json.dumps({k: record[k] for k in ('n', 'ok', 'exit', 'snapshot')}, indent=2))
    print(text)
    if record.get('not_logged_in'):
        print('xmemcli is not signed in; run: ' + login_hint(cli.api_url), file=sys.stderr)
        return 4
    return 0 if code == 0 else 1


def ordered(mutations):
    """Objects before relations, each kind in its given order."""
    for entry in mutations:
        if not isinstance(entry, dict) or len(entry) != 1 or next(iter(entry)) not in ('object_mutation', 'relation_mutation'):
            raise SystemExit('every entry is one {"object_mutation": ...} or {"relation_mutation": ...}')
    objects = [m for m in mutations if 'object_mutation' in m]
    relations = [m for m in mutations if 'relation_mutation' in m]
    return objects, relations


def command_batch(args, cli):
    run_dir = Path(args.run_dir)
    mutations = json.loads(Path(args.source).read_text(encoding='utf-8'))
    if not isinstance(mutations, list) or not mutations:
        raise SystemExit(f'{args.source}: expected a non-empty JSON array of structured mutations')
    objects, relations = ordered(mutations)
    seed = run_dir / 'seed'
    seed.mkdir(exist_ok=True)
    for old in seed.glob('*.json'):
        old.unlink()
    written, number = [], 0
    for label, group in (('objects', objects), ('relations', relations)):
        for start in range(0, len(group), args.size):
            number += 1
            path = seed / f'{number:02d}-{label}.json'
            path.write_text(json.dumps(group[start:start + args.size], ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            written.append({'file': path.name, 'mutations': len(group[start:start + args.size])})
    print(json.dumps({'objects': len(objects), 'relations': len(relations), 'batches': written}, indent=2))
    return 0


def batches(run_dir, size=BATCH_SIZE):
    seed = Path(run_dir) / 'seed'
    files = sorted(seed.glob('*.json'))
    if not files:
        raise SystemExit(f'no seed batches under {seed}')
    for path in files:
        mutations = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(mutations, list) or not mutations or len(mutations) > size:
            raise SystemExit(f'{path.name}: expected a JSON array of 1 to {size} mutations')
        ordered(mutations)
        yield path, mutations


def change_summary(changes):
    """'created 50 objects, updated 0, ...' from a write's changes: counts only, never the records.

    xmemcli 1.9 reports created/updated/deleted as {objects: [...], relations: [...]}; earlier ones as lists."""
    def count(value):
        if isinstance(value, list):
            return str(len(value))
        if isinstance(value, dict):
            parts = [f'{len(v)} {k}' for k, v in value.items() if isinstance(v, list) and v]
            return ' and '.join(parts) or '0'
        return str(value)
    if not isinstance(changes, dict):
        return 'no changes reported'
    return ', '.join(f'{k} {count(v)}' for k, v in changes.items() if k not in NOTE_BUCKETS) or 'no changes reported'


def seed_digest(run_dir):
    digest = hashlib.sha256()
    for path, _ in batches(run_dir):
        digest.update(path.name.encode('utf-8') + b'\0' + path.read_bytes())
    return digest.hexdigest()


def current(state, role):
    instance = state['instances'].get(role)
    return instance if instance and not instance.get('deleted_at') else None


def tested(state, digest, run_dir, api_url):
    """Whether a trial instance at this origin, built from this schema, took every batch of this seed and answered a probe."""
    trial = state['instances'].get('trial') or {}
    return bool(trial.get('api_url') == api_url and trial.get('schema_sha256') == digest and trial.get('seeded') and not trial.get('dropped') and trial.get('seed_sha256') == seed_digest(run_dir)
                and any(p['ok'] for p in trial.get('probes', [])))


def command_create(args, cli):
    run_dir = Path(args.run_dir)
    digest = schema_digest(run_dir)
    state = load_state(run_dir)
    validated = [v for v in state['validations'] if v['schema_sha256'] == digest and v['ok']]
    if not validated:
        raise SystemExit('this xmd-schema.yml has not passed `validate` yet; validate it first')
    if args.role == 'final' and not tested(state, digest, run_dir, cli.api_url) and not args.untested:
        raise SystemExit('create the final instance after the trial: create --role trial at this origin, seed it with this same schema and seed until every record is stored, and probe it')
    existing = current(state, args.role)
    if existing:
        if not args.replace:
            print(json.dumps({'role': args.role, 'instance_id': existing['id'], 'name': existing['name'], 'existing': True}, indent=2))
            return 0
        if args.role == 'final':
            raise SystemExit(f'the final instance {existing["id"]} already exists; this skill never replaces it. Update its schema or seed it deliberately instead.')
        delete(cli, state, 'trial', run_dir)
    name = args.name
    if args.role == 'trial':
        name += f' (trial {run_dir.name})'
    words = ['instance', 'create', '--name', name, '--schema-file', str(run_dir / 'xmd-schema.yml')]
    if args.description:
        words += ['--description', args.description]
    _, document, output, _ = cli.run(*words)
    identifier = find(document, 'instance_id') or find(document, 'id')
    if not identifier:
        raise SystemExit('instance create did not report an instance id:\n' + output)
    state['instances'][args.role] = {'id': identifier, 'name': name, 'api_url': cli.api_url, 'schema_sha256': digest,
                                     'created_at': now(), 'console_url': find(document, 'console_url'),
                                     'batches': [], 'seeded': False, 'probes': []}
    save_state(run_dir, state)
    print(json.dumps({'role': args.role, 'instance_id': identifier, 'name': name, 'console_url': find(document, 'console_url')}, indent=2))
    return 0


def instance_for(state, role):
    instance = current(state, role)
    if not instance:
        raise SystemExit(f'no {role} instance in this run; create it with `create --role {role}` first')
    return instance


# Advisory buckets a write's `changes` may carry (xmemcli prints them as notes). A record under unbound_records that was
# not written, or under skipped_candidates, is one the seed asked for and the instance does not hold.
NOTE_BUCKETS = ('unbound_records', 'skipped_candidates', 'unmatched_deletes', 'merge_contradictions', 'orphaned_records')


def write_notes(changes):
    """(notes, dropped): the advisory entries of one write, and how many of the seed's records it did not store."""
    if not isinstance(changes, dict):
        return {}, 0
    notes = {k: changes[k] for k in NOTE_BUCKETS if changes.get(k)}
    unbound = notes.get('unbound_records') or []
    dropped = sum(1 for r in unbound if not (isinstance(r, dict) and r.get('written') is True)) if isinstance(unbound, list) else 0
    skipped = notes.get('skipped_candidates') or []
    dropped += len(skipped) if isinstance(skipped, list) else 0
    return notes, dropped


def command_seed(args, cli):
    run_dir = Path(args.run_dir)
    state = load_state(run_dir)
    instance = None if args.dry_run and not current(state, args.role) else instance_for(state, args.role)
    data = seed_digest(run_dir)
    if instance and instance['batches'] and instance.get('seed_sha256') != data and not args.dry_run:
        raise SystemExit('the seed changed after batches were sent to this instance; for the trial, recreate it with '
                         '`create --role trial --replace` and seed it again')
    if instance and not args.dry_run:
        instance['seed_sha256'] = data
    sent = {b['file'] for b in instance['batches']} if instance else set()
    total = 0
    for number, (path, mutations) in enumerate(batches(run_dir), start=1):
        if number < args.start or (path.name in sent and not args.start > 1):
            continue
        command = cli.argv('write', '--mutations-file', str(path), instance=instance['id'] if instance else '<instance id>')
        print(f'[{number}] {path.name}: {len(mutations)} mutations · {shlex.join(command)}')
        total += len(mutations)
        if args.dry_run:
            continue
        code, document, output, error = cli.run('write', '--mutations-file', str(path), instance=instance['id'], check=False)
        if code != 0:
            sys.stderr.write(error + '\n' + output + '\n')
            save_state(run_dir, state)
            raise SystemExit(f'batch {number} ({path.name}) failed; fix the cause and run seed again, which resumes there')
        changes = find(document, 'changes')
        notes, dropped = write_notes(changes)
        summary = change_summary(changes)
        record = {'file': path.name, 'mutations': len(mutations), 'sent_at': now(), 'summary': summary}
        if notes:
            record['notes'] = notes
        if dropped:
            record['dropped'] = dropped
        instance['batches'].append(record)
        save_state(run_dir, state)
        print(f'    ok · {summary}')
        for bucket, entries in notes.items():
            for entry in entries if isinstance(entries, list) else [entries]:
                print(f'    note: {bucket} {json.dumps(entry, ensure_ascii=False)}')
        if dropped:
            print(f'    {dropped} record(s) of this batch were not stored; fix the mutations (keys, relation roles) before trusting this schema', file=sys.stderr)
    if instance and not args.dry_run:
        instance['seeded'] = {b['file'] for b in instance['batches']} >= {p.name for p, _ in batches(run_dir)}
        instance['seed_mutations'] = sum(b['mutations'] for b in instance['batches'])
        instance['dropped'] = sum(b.get('dropped', 0) for b in instance['batches'])
        save_state(run_dir, state)
        if instance['dropped']:
            print(f'{instance["dropped"]} record(s) were not stored; this {args.role} instance does not hold the whole seed', file=sys.stderr)
    print(f'{"would send" if args.dry_run else "sent"} {total} mutations')
    return 0


def command_probe(args, cli):
    run_dir = Path(args.run_dir)
    state = load_state(run_dir)
    instance = instance_for(state, args.role)
    failed = 0
    for query in args.queries:
        code, document, output, error = cli.run('read', query, instance=instance['id'], check=False)
        answer = find(document, 'answer') if document is not None else None
        record = {'query': query, 'at': now(), 'ok': code == 0, 'answer': (answer if isinstance(answer, str) else output or error)[:2000]}
        instance['probes'].append(record)
        failed += code != 0
        print(json.dumps(record, ensure_ascii=False, indent=2))
    save_state(run_dir, state)
    return 1 if failed else 0


EXIT_NEEDS_PERSON = 5


def exists(cli, identifier):
    """Whether the instance is still visible to this key: `instance get` answers 404 once it is gone."""
    code, document, output, error = cli.run('instance', 'get', identifier, check=False)
    if code == 0:
        return True
    if isinstance(document, dict) and document.get('status') == 404:
        return False
    sys.stderr.write(error + '\n' + output + '\n')
    raise SystemExit(f'cannot tell whether instance {identifier} still exists; run `check` and try again')


def delete(cli, state, role, run_dir):
    """Delete this run's instance of `role`, recording it once `instance get` no longer finds it.

    xmemcli deletes only for a person at a terminal who types yes; scripted or piped input is refused by design. So
    this asks xmemcli to prompt when stdin is a terminal, and otherwise prints the command for the maintainer to run
    themselves and stops; run again afterwards and it records the deletion it finds."""
    instance = instance_for(state, role)
    if exists(cli, instance['id']):
        argv = cli.argv('instance', 'delete', instance['id'])
        if not sys.stdin.isatty():
            by_hand = [w for w in argv if w != '--json']
            print(f'xmemcli deletes an instance only for a person at a terminal who types yes. Run this in your own terminal, '
                  f'then this command again, which records the deletion:\n  {shlex.join(by_hand)}', file=sys.stderr)
            raise SystemExit(EXIT_NEEDS_PERSON)
        print(f'xmemcli asks you to confirm deleting {instance["name"]} ({instance["id"]}):', file=sys.stderr)
        subprocess.run(argv, stdout=subprocess.DEVNULL)  # the prompt is on stderr, the answer on stdin
        if exists(cli, instance['id']):
            raise SystemExit(f'instance {instance["id"]} was not deleted')
    instance['deleted_at'] = now()
    save_state(run_dir, state)
    return instance


def command_delete_trial(args, cli):
    state = load_state(args.run_dir)
    instance = delete(cli, state, 'trial', args.run_dir)
    print(json.dumps({'deleted': instance['id'], 'name': instance['name']}, indent=2))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--api-url', help='API origin the maintainer confirmed (default: the one instance.json recorded, then $XMEM_API_URL, '
                        'the .xmemrc.json origin, xmemory-deployment.json, https://api.xmemory.ai)')
    parser.add_argument('--xmemcli', default=os.environ.get('XMEMCLI', 'uvx xmemcli@latest'), help='Command that runs xmemcli (default $XMEMCLI or "uvx xmemcli@latest")')
    commands = parser.add_subparsers(dest='command', required=True)
    for name, text in (('check', 'Check xmemcli, the origin and the signed-in key.'), ('validate', 'Validate xmd-schema.yml and keep the attempt.'),
                       ('status', 'Print instance.json.'), ('origin', 'Print the origin this run would use, recording nothing.'), ('delete-trial', 'Delete the trial instance this run created.')):
        commands.add_parser(name, help=text).add_argument('run_dir')
    batch = commands.add_parser('batch', help=f'Split structured mutations into seed/ batches of {BATCH_SIZE}.')
    batch.add_argument('run_dir')
    batch.add_argument('source', help='A JSON array of object_mutation and relation_mutation entries.')
    batch.add_argument('--size', type=int, default=BATCH_SIZE, choices=range(1, BATCH_SIZE + 1), metavar=f'1-{BATCH_SIZE}',
                       help=f'Mutations per write (default and most {BATCH_SIZE}; smaller when writes time out).')
    create = commands.add_parser('create', help='Create the trial or final instance from the validated schema.')
    create.add_argument('run_dir')
    create.add_argument('--role', choices=ROLES, required=True)
    create.add_argument('--name', required=True, help='Instance name; the trial gets "(trial <run>)" appended.')
    create.add_argument('--description')
    create.add_argument('--replace', action='store_true', help='Trial only: delete the trial instance this run created and create it again.')
    create.add_argument('--untested', action='store_true', help='Final only: skip the trial requirement (the maintainer asked for it).')
    seed = commands.add_parser('seed', help='Send the seed batches to the trial or final instance.')
    seed.add_argument('run_dir')
    seed.add_argument('--role', choices=ROLES, required=True)
    seed.add_argument('--start', type=int, default=1, help='Send from this batch number (1-based), including ones already sent.')
    seed.add_argument('--dry-run', action='store_true', help='Check the batches and print the writes without sending anything.')
    probe = commands.add_parser('probe', help='Read from the trial or final instance and keep the answers.')
    probe.add_argument('run_dir')
    probe.add_argument('--role', choices=ROLES, required=True)
    probe.add_argument('queries', nargs='+')
    args = parser.parse_args()
    if not Path(args.run_dir).is_dir():
        parser.error(f'{args.run_dir}: not a run directory')
    cli = Cli(args)
    if args.command == 'status':
        print(json.dumps(load_state(args.run_dir), ensure_ascii=False, indent=2))
        return 0
    if args.command == 'origin':
        print(json.dumps({'api_url': cli.api_url, 'origin_from': cli.origin_source,
                          'recorded': cli.origin_source == 'instance.json'}, indent=2))
        return 0
    return {'check': command_check, 'validate': command_validate, 'batch': command_batch, 'create': command_create,
            'seed': command_seed, 'probe': command_probe, 'delete-trial': command_delete_trial}[args.command](args, cli)


if __name__ == '__main__':
    sys.exit(main())
