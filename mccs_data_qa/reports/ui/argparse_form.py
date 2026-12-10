"""argparse_form: Describe an argparse parser as form fields, and turn field values back into argv.

Also keeps each script's parser and form values for the UI (PARSERS, FORM_VALUES), and hides fields that only
apply for some values of another field (hidden_dests()).
"""

import argparse
import copy
import hashlib
import importlib
import importlib.util
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

# Field kinds. switch: store_true; select: choices; multiselect: choices with nargs '+'/'*';
# number: int/float; list: nargs '+'/'*' without choices, as space-separated text;
# optional: an option with nargs '?' and a const (e.g. --lossy [STEP]), as a switch and a value; text: anything else
PARSERS: dict[str, argparse.ArgumentParser] = {}  # By module
PARSER_ERRORS: dict[str, str] = {}  # Why a script's parser could not be loaded, by module
FORM_VALUES: dict[tuple[str, str], dict] = {}  # Form values by (key, module): a browser's options persist across its pages


@dataclass
class Field:
    """One argparse argument as a form field."""

    dest: str
    flag: str | None  # Longest option string, None for a positional
    kind: str
    default: object
    required: bool
    help: str
    group: str
    nargs: str | int | None
    choices: list | None
    type: type | None
    const: object = None

    @property
    def value_key(self) -> str:
        """Key of an 'optional' field's value in the form values; its own dest holds whether it is on."""
        return f'{self.dest}_value'


def _help(action: argparse.Action) -> str:
    """Help text with its %(default)s style placeholders filled."""
    try:
        return (action.help or '') % {**vars(action), 'default': action.default}
    except (KeyError, TypeError, ValueError):
        return action.help or ''


def _kind(action: argparse.Action) -> str:
    """Form field kind of an argparse action."""
    if isinstance(action, argparse._StoreTrueAction):
        return 'switch'
    if not isinstance(action, argparse._StoreAction):
        raise NotImplementedError(f'argparse action {type(action).__name__} for {action.dest!r}')
    if action.option_strings and action.nargs == '?' and action.const is not None:
        return 'optional'
    multi = action.nargs in ('+', '*')
    if action.choices:
        return 'multiselect' if multi else 'select'
    if multi:
        return 'list'
    return 'number' if action.type in (int, float) else 'text'


def form_fields(parser: argparse.ArgumentParser) -> list[Field]:
    """Form fields for each argument of a parser, in argparse group order.

    Args:
        parser (argparse.ArgumentParser): Parser to describe.

    Returns:
        fields (list[Field]): One per argument, excluding -h. Group titles are in `Field.group`.

    Raises:
        NotImplementedError: For an argparse action other than store and store_true.
    """
    fields = []
    for group in parser._action_groups:
        for action in group._group_actions:
            if isinstance(action, argparse._HelpAction):
                continue
            positional = not action.option_strings
            fields.append(
                Field(
                    dest=action.dest,
                    flag=None if positional else max(action.option_strings, key=len),
                    kind=_kind(action),
                    default=action.default,
                    required=(action.nargs not in ('?', '*')) if positional else action.required,
                    help=_help(action),
                    group=group.title or '',
                    nargs=action.nargs,
                    choices=list(action.choices) if action.choices else None,
                    type=action.type,
                    const=action.const,
                )
            )
    return fields


def default_values(fields: list[Field]) -> dict:
    """Initial form value of each field, by dest. 'list' fields are text, 'multiselect' fields lists, and
    'optional' fields whether they are on, with their value under `Field.value_key`."""
    values = {}
    for f in fields:
        if f.kind == 'optional':
            values[f.dest] = f.default is not None
            values[f.value_key] = f.const if f.default is None else f.default
        elif f.kind == 'switch':
            values[f.dest] = bool(f.default)
        elif f.kind == 'multiselect':
            values[f.dest] = list(f.default or [])
        elif f.kind == 'list':
            values[f.dest] = shlex.join(map(str, f.default or []))
        elif f.kind == 'number':
            values[f.dest] = f.default
        else:
            values[f.dest] = '' if f.default is None else f.default
    return values


def missing_required(fields: list[Field], values: dict) -> list[str]:
    """Dests of required fields that are empty."""
    return [f.dest for f in fields if f.required and values.get(f.dest) in (None, '', [])]


def _tokens(f: Field, v) -> list[str]:
    """Values of a nargs '+'/'*' field as argv tokens."""
    return shlex.split(v) if f.kind == 'list' else [str(x) for x in v]


def _number(f: Field, v) -> str:
    """A number field's value as an argv token."""
    return str(int(v)) if f.type is int else repr(float(v))


def hidden_dests(values: dict, only_when: dict[str, dict[str, tuple]]) -> set[str]:
    """Dests of fields that don't apply to the form values.

    Args:
        values (dict): Form values.
        only_when (dict): {controlling dest: {dest: values of the controlling field it applies for}}, e.g.
            {'cal_model': {'sun_fwhm': ('sun+sky',)}}. Nothing is hidden while the controlling field is empty.
    """
    return {
        dest
        for ctrl, deps in only_when.items()
        if values.get(ctrl)
        for dest, allowed in deps.items()
        if values[ctrl] not in allowed
    }


def build_argv(fields: list[Field], values: dict, hidden=()) -> list[str]:
    """Command-line arguments for form values: positionals first, then options that differ from their default.

    Args:
        fields (list[Field]): Output of `form_fields()`.
        values (dict): Value per dest, as from `default_values()`.
        hidden: Dests of fields left at their default, e.g. from `hidden_dests()`.

    Returns:
        argv (list[str]): Arguments for the script's own parser. Single-valued options are `--flag=value`
            so that values starting with '-' parse.
    """
    if hidden:
        values = values | default_values([f for f in fields if f.dest in hidden])
    pos, opts = [], []
    for f in fields:
        v = values[f.dest]
        if f.kind == 'optional':
            if v:
                x = values.get(f.value_key) or f.const  # An empty value takes the const
                opts.append(f'{f.flag}={_number(f, x) if f.type in (int, float) else x}')
        elif f.flag is None:
            if f.nargs in ('+', '*'):
                pos += _tokens(f, v)
            elif v not in (None, ''):
                pos.append(str(v))
        elif f.kind == 'switch':
            if bool(v) != bool(f.default):
                opts.append(f.flag)
        elif f.kind in ('list', 'multiselect'):
            tokens = _tokens(f, v)
            if tokens != [str(x) for x in (f.default or [])] and (tokens or f.nargs == '*'):
                opts += [f.flag, *tokens]
        elif f.kind == 'number':
            if v is not None and (f.default is None or float(v) != float(f.default)):
                opts.append(f'{f.flag}={_number(f, v)}')
        elif v not in (None, '') and v != f.default:
            opts.append(f'{f.flag}={v}')
    return pos + opts


class _ParseError(Exception):
    pass


def _raise(message: str):
    raise _ParseError(message)


def argv_error(parser: argparse.ArgumentParser, argv: list[str]) -> str:
    """argparse's error for argv, e.g. "argument --n: invalid int value: 'x'", or '' if it parses.

    Parses only: unlike `parse_args()` it neither prints nor exits, so a UI can check argv before it launches.
    """
    # A shallow copy, so the cached parser keeps its own error(); parsing doesn't change the actions
    p = copy.copy(parser)
    p.error = _raise
    try:
        p.parse_args(argv)
    except _ParseError as e:
        return str(e)
    return ''


def import_script(module: str):
    """Import a script: a dotted module, or a .py file (a custom task), with its folder on sys.path while it loads so
    that it can import its neighbours, as it can when run as `python FILE`."""
    if not module.endswith('.py'):
        return importlib.import_module(module)
    path = Path(module)
    # A unique name per file, so two tasks with the same file name don't replace each other in sys.modules
    name = f'mccs_ui_task_{path.stem}_{hashlib.sha1(str(path).encode()).hexdigest()[:8]}'
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f'Cannot import {path}')
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    sys.path.insert(0, str(path.parent))
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    finally:
        sys.path.remove(str(path.parent))
    return mod


def load_parser(module: str) -> argparse.ArgumentParser:
    """Import a script (a module, or a custom task's .py file) and keep its `build_parser()` in PARSERS. Can take
    seconds: call from a thread."""
    try:
        PARSERS[module] = import_script(module).build_parser()
    except Exception as err:
        PARSER_ERRORS[module] = f'{type(err).__name__}: {err}'  # Shown on its card, which would wait for it otherwise
        raise
    PARSER_ERRORS.pop(module, None)
    return PARSERS[module]


def form_state(module: str, hide=(), key: str = '') -> tuple[list[Field], dict]:
    """Form fields of a loaded script, without the dests in hide, and their values, kept in FORM_VALUES per key
    (e.g. a browser's id, so each user has their own options)."""
    fields = [f for f in form_fields(PARSERS[module]) if f.dest not in hide]
    return fields, FORM_VALUES.setdefault((key, module), default_values(fields))
