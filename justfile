set positional-arguments

_default:
    @just --list

# Install dependencies and enable the git hooks
setup:
    scripts/check.sh deps
    git config core.hooksPath .githooks

# The whole gate, as CI runs it
check:
    scripts/check.sh

# Ruff check and format check
lint:
    scripts/check.sh lint

# Fix what ruff can fix
fix:
    scripts/check.sh fix

# Build the hosted Worker's modules, then pytest with any arguments, e.g. just test -m "unit and not guard"
test *args:
    scripts/check.sh build
    uv run --locked pytest "$@"
