# Developer tasks. Run `just` to list them.

# List available recipes
default:
    @just --list

# Create or refresh the development environment
setup:
    uv sync

# Check linting and formatting
lint:
    uv run ruff check
    uv run ruff format --check

# Fix linting and formatting in place
fmt:
    uv run ruff check --fix
    uv run ruff format

# Run the test suite (extra arguments are passed to pytest)
test *args:
    uv run pytest {{args}}

# Lint and test
check: lint test

# Build the wheel and sdist into dist/
build:
    uv build

# Install the music-sort command for the current user
install:
    uv tool install --reinstall .
