"""Safe command line around install_plan and install_transaction.

    install_global.py --root DIR --legacy DIR [preview] [--names]
    install_global.py --root DIR --legacy DIR prepare --vault DIR
    install_global.py --root DIR apply --vault DIR --yes
    install_global.py --root DIR verify --vault DIR --expect applied|recovered
    install_global.py --root DIR recover --vault DIR --yes

preview, the default, only reads. prepare stages the plan in a new vault and
never writes to the root; the plan is read again before and after and has to
be the same. apply and recover switch the root through a prepared vault and
need --yes; recover may be repeated. verify confirms that every entry of a
vault is in its applied or its recovered state (on drift the library keeps a
copy of the drifted entry inside the vault). The umask is narrowed to 077:
nothing written is open to group or others. Entry contents, secrets and
tracebacks are never printed. OpenCode sessions are not checked or closed
here: that gate is external.
"""
import argparse
import os
from pathlib import Path
import sys

from install_plan import directory, plan
from install_transaction import Conflict, exclusive, finish, load, state
from install_transaction import apply as switch, prepare as stage, recover as restore

SOURCE = Path(__file__).resolve().parents[1]
PROGRAM = "install_global"
KINDS = ("link", "text", "park")
USAGE = 2
REFUSED = 1


def kind(value):
    """What a plan entry becomes: a link, a text or a parked entry."""
    return "link" if isinstance(value, Path) else "text" if value is not None else "park"


def tally(values):
    """Counts per kind, in a fixed order."""
    counts = dict.fromkeys(KINDS, 0)
    for value in values:
        counts[kind(value)] += 1
    return counts


def unchanged(first, second, advice):
    """Refuse when the same plan read twice is not the same."""
    if first != second:
        raise Conflict(f"inputs changed while planning; {advice}")


def read(root, legacy):
    """The plan and the state of every entry, the plan being the same on both sides."""
    first = plan(root, SOURCE, legacy)
    before = {name: state(root / name) for name in first}
    second = plan(root, SOURCE, legacy)
    unchanged(first, second, "nothing was prepared")
    return second, before


def confirm(args):
    """Commands that change the root need --yes."""
    if not args.yes:
        raise Conflict(f"{args.command} changes the root; --yes confirms")


def preview(args, root, out):
    """Counts of what every managed entry becomes; --names adds one line per entry."""
    legacy = directory(args.legacy)
    entries = plan(root, SOURCE, legacy)
    counts = tally(entries.values())
    out(f"root {root}")
    out(f"source {SOURCE}")
    out(f"legacy {legacy}")
    if args.names:
        for name, value in entries.items():
            out(f"{kind(value)} {name}")
    out(f"entries {len(entries)}: " + ", ".join(f"{name} {count}" for name, count in counts.items()))


def prepare(args, root, out):
    """Stage the plan in a new vault; the root is only read."""
    vault = Path(args.vault)
    if os.path.lexists(vault):
        raise Conflict("the vault must be a new path")
    legacy = directory(args.legacy)
    entries, before = read(root, legacy)
    stage(root, vault, (SOURCE, legacy, root / "agent"), entries, before)
    unchanged(entries, plan(root, SOURCE, legacy), "do not apply this vault")
    out(f"prepared {vault}: entries {len(entries)}")


def apply(args, root, out):
    """Switch the root to the plan staged in the vault."""
    confirm(args)
    out(f"applied {switch(Path(args.vault), root)} steps")


def verify(args, root, out):
    """Every entry of the vault is in its applied or its recovered state."""
    vault = Path(args.vault)
    with exclusive(vault.parent):
        scope, entries = load(vault, root)
        finish(scope, vault, entries, args.expect == "recovered")
    out(f"verified {args.expect}: entries {len(entries)}")


def recover(args, root, out):
    """Switch the root back to what the vault recorded; may be repeated."""
    confirm(args)
    out(f"recovered {restore(Path(args.vault), root)} steps")


class Parser(argparse.ArgumentParser):
    """A usage error prints the usage and never the arguments."""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(USAGE, f"{PROGRAM}: invalid usage\n")


def parser():
    """--root is always explicit; --legacy belongs to the two planning commands."""
    top = Parser(prog=PROGRAM, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    top.add_argument("--root", required=True, type=Path, help="installation directory to switch")
    top.add_argument("--legacy", type=Path, help="configuration directory the root links into (planning)")
    commands = top.add_subparsers(dest="command", title="command", parser_class=Parser)
    top.set_defaults(command="preview", run=preview, planning=True, names=False)
    show = commands.add_parser("preview", help="what every managed entry becomes (default)")
    show.add_argument("--names", action="store_true", help="one line per entry: kind and name")
    show.set_defaults(run=preview, planning=True)
    make = commands.add_parser("prepare", help="stage the plan in a new vault")
    make.add_argument("--vault", required=True, type=Path, help="new directory under a private parent")
    make.set_defaults(run=prepare, planning=True)
    for name, run in (("apply", apply), ("recover", recover)):
        command = commands.add_parser(name, help=f"{name} the root through a prepared vault")
        command.add_argument("--vault", required=True, type=Path, help="a vault prepare made")
        command.add_argument("--yes", action="store_true", help="confirm the change of the root")
        command.set_defaults(run=run, planning=False)
    check = commands.add_parser("verify", help="check a vault against the root")
    check.add_argument("--vault", required=True, type=Path, help="a vault prepare made")
    check.add_argument("--expect", required=True, choices=("applied", "recovered"))
    check.set_defaults(run=verify, planning=False)
    return top


def emit(line):
    print(line, flush=True)


def refuse(text):
    """One line on stderr, nothing else; the exit code of a refusal."""
    print(f"{PROGRAM}: refused: {text}", file=sys.stderr, flush=True)
    return REFUSED


def main(argv=None):
    """Exit code: 0 done, 1 refused, 2 invalid usage."""
    os.umask(0o077)
    try:
        args = parser().parse_args(argv)
        if args.planning != (args.legacy is not None):
            raise Conflict("--legacy is required to plan" if args.planning else "--legacy is not used with a vault")
        args.run(args, directory(args.root), emit)
        return 0
    except BlockingIOError:
        return refuse("another transaction holds the vault directory")
    except (Conflict, ValueError, OSError) as error:
        return refuse(error)
    except Exception as error:
        return refuse(type(error).__name__)
    except KeyboardInterrupt:
        return refuse("interrupted")


if __name__ == "__main__":
    sys.exit(main())
