"""test_custom_tasks: custom report tasks from a YAML tasks file, for mccs_data_qa/reports/ui/custom_tasks.py."""

import asyncio
import time
from pathlib import Path

import pytest
import yaml
from mccs_data_qa.reports.ui.argparse_form import PARSER_ERRORS, PARSERS, load_parser

pytest.importorskip('nicegui')
from mccs_data_qa.reports.ui import calsets, custom_tasks, jobs

# A minimal task script, as a user would write one: report.input_parser() and an index.html in --outdir
TASK_SCRIPT = '''"""Toy task."""
from pathlib import Path

from mccs_data_qa.reports.report import input_parser
from helper import GREETING  # A module beside the script


def build_parser():
    p = input_parser(__doc__, outdir='toy')
    p.add_argument('--caldir', default=None)
    p.add_argument('--n', type=int, default=3)
    p.add_argument('--loud', action='store_true')
    return p


if __name__ == '__main__':
    args = build_parser().parse_args()
    print(GREETING, args.n, flush=True)
    Path(args.outdir).mkdir(parents=True, exist_ok=True)
    (Path(args.outdir) / 'index.html').write_text(f'<p>{args.datadir} {args.caldir} {args.n} {args.loud}</p>')
'''


@pytest.fixture
def task_file(tmp_path):
    """A tasks file with one valid task, its script in a subfolder beside a helper module it imports."""
    (tmp_path / 'tasks').mkdir()
    (tmp_path / 'tasks' / 'toy.py').write_text(TASK_SCRIPT)
    (tmp_path / 'tasks' / 'helper.py').write_text("GREETING = 'hello'\n")
    path = tmp_path / 'ui-tasks.yaml'
    entry = {'name': 'toy', 'script': 'tasks/toy.py', 'icon': 'science', 'title': 'Toy', 'desc': 'A toy task.'}
    path.write_text(yaml.safe_dump({'tasks': [entry | {'picks': 'optional', 'priority': True}]}))
    return path


@pytest.fixture(autouse=True)
def clean():
    """Leave the built-in tasks as they were, for the other tests (e.g. SCRIPTS matches report.REPORTS)."""
    before = (dict(calsets.SCRIPTS), list(calsets.OPTIONAL_CAL), list(calsets.NEEDS_CAL), list(calsets.PRIORITY))
    yield
    custom_tasks.unregister()
    assert (dict(calsets.SCRIPTS), calsets.OPTIONAL_CAL, calsets.NEEDS_CAL, calsets.PRIORITY) == before


def test_load_tasks(task_file):
    (t,) = custom_tasks.load_tasks(task_file)
    assert t.name == 'toy'
    assert Path(t.script) == task_file.parent / 'tasks' / 'toy.py'
    assert Path(t.script).is_absolute()  # Jobs run in the run folder, not beside the tasks file
    assert (t.picks, t.priority, t.day_only) == ('optional', True, False)


@pytest.mark.parametrize(
    ('change', 'why'),
    [
        ({'name': 'quicklook'}, 'taken'),
        ({'name': 'convert'}, 'taken'),  # A set's conversion log folder
        ({'name': 'Bad-Name'}, 'lower case'),
        ({'script': 'tasks/missing.py'}, 'does not exist'),
        ({'script': 'no_such_pkg.no_module'}, 'not found'),
        ({'script': 'diagnose'}, 'dotted module'),
        ({'picks': 'many'}, 'picks'),
        ({'priority': 'yes'}, 'true or false'),
        ({'title': ''}, 'title is required'),
        ({'colour': 'red'}, 'unknown keys'),
    ],
)
def test_bad_entries_skipped(task_file, change, why):
    """A bad entry is skipped with a warning saying why; the good ones still load."""
    from loguru import logger

    good = yaml.safe_load(task_file.read_text())['tasks'][0]
    bad = good | {'name': 'other'} | change
    task_file.write_text(yaml.safe_dump({'tasks': [good, bad]}))
    messages = []
    sink = logger.add(messages.append, level='WARNING')
    try:
        tasks = custom_tasks.load_tasks(task_file)
    finally:
        logger.remove(sink)
    assert [t.name for t in tasks] == ['toy']
    assert any(why in m for m in messages), messages


def test_bad_files(tmp_path):
    assert custom_tasks.load_tasks(tmp_path / 'missing.yaml') == []
    (tmp_path / 'x.yaml').write_text('- just a list\n')
    assert custom_tasks.load_tasks(tmp_path / 'x.yaml') == []


def test_register(task_file):
    assert custom_tasks.load_and_register([task_file]) == ['toy']
    assert calsets.SCRIPTS['toy'].endswith('toy.py')
    assert calsets.INFO['toy'] == ('science', 'Toy', 'A toy task.')
    assert 'toy' in calsets.OPTIONAL_CAL and 'toy' in calsets.PRIORITY and 'toy' not in calsets.NEEDS_CAL
    assert list(calsets.SCRIPTS)[-1] == 'toy'  # Its card comes after the built-in ones
    # Registering it again (e.g. two files with the same name) is skipped
    assert custom_tasks.register(custom_tasks.load_tasks(task_file)) == []


def test_tasks_files_env(tmp_path, monkeypatch):
    monkeypatch.setenv(custom_tasks.ENV, f'{tmp_path / "a.yaml"}:{tmp_path / "b.yaml"}')
    assert custom_tasks.tasks_files(None) == [tmp_path / 'a.yaml', tmp_path / 'b.yaml']
    assert custom_tasks.tasks_files([Path('c.yaml')]) == [Path('c.yaml')]


def test_form_and_argv(task_file, tmp_path):
    """The task's form and the set's arguments make an argv its own parser takes, as the queue runs it."""
    custom_tasks.load_and_register([task_file])
    module = jobs.module_of(calsets.SCRIPTS['toy'])
    parser = load_parser(module)
    assert module in PARSERS
    fields, values = calsets.report_form('toy', key='test')
    assert {f.dest for f in fields} >= {'n', 'loud'} and 'datadir' not in {f.dest for f in fields}
    values |= {'n': 7, 'loud': True}
    setdir, caldir = tmp_path / 'set', tmp_path / 'set' / 'reports' / 'calibration' / 'run1'
    job = calsets.report_job(setdir, 'toy', calsets.form_argv(fields, values), caldirs=[caldir])
    assert job.priority and job.dir == setdir / 'reports' / 'toy'
    args = parser.parse_args(job.command_argv())
    assert (Path(args.datadir), Path(args.outdir), Path(args.caldir)) == (setdir, job.dir, caldir)
    assert (args.n, args.loud) == (7, True)
    assert calsets.form_error(setdir, 'toy', job.argv, [caldir]) == ''


def test_parser_error_recorded(tmp_path):
    """A script that doesn't import is recorded, so its card says why instead of waiting for it."""
    bad = tmp_path / 'bad.py'
    bad.write_text('import no_such_module_xyz\n')
    with pytest.raises(ModuleNotFoundError):
        load_parser(str(bad))
    assert 'no_such_module_xyz' in PARSER_ERRORS.pop(str(bad))


def test_execute_path_script(task_file, tmp_path):
    """A .py task runs as `python FILE` in its run folder, with its neighbours importable, and writes its report."""
    (t,) = custom_tasks.load_tasks(task_file)
    d = tmp_path / 'set' / 'reports' / 'toy'
    r = jobs.Run(d, t.script, ['--datadir=/data', '--outdir', str(d), '--n=5'], time.time(), live=True)
    assert r.command.startswith(f'python {t.script} ')
    d.mkdir(parents=True)
    done = []
    asyncio.run(jobs.execute(r, done.append, lambda: None))
    assert r.status == 'done', list(r.lines)
    assert 'hello 5' in r.lines
    assert r.report() is not None and '/data None 5 False' in r.report().read_text()
    assert done == [r]


def test_script_argv():
    """Built-in scripts still run as modules; a .py task as a file."""
    assert jobs.script_argv('diagnose') == ['-m', 'mccs_data_qa.reports.diagnose']
    assert jobs.script_argv('mypkg.my_task') == ['-m', 'mypkg.my_task']
    assert jobs.script_argv('/x/my_task.py') == ['/x/my_task.py']
