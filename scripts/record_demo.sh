#!/bin/sh
# Record the README demo from real output in a throwaway home. See docs/demo.md.
#   scripts/record_demo.sh prepare       make the throwaway folder
#   scripts/record_demo.sh run FOLDER    the part to record
set -eu

usage() {
    echo "usage: $0 prepare | run FOLDER" >&2
    exit 2
}

# run a command with nothing from this shell except what the demo needs
isolated() {
    env -i HOME="$demo/home" TERM="${TERM:-xterm-256color}" \
        PATH="$demo/bin:$demo/home/.local/bin:/usr/bin:/bin" \
        DISABLE_AUTOUPDATER=1 \
        ${ANTHROPIC_API_KEY:+ANTHROPIC_API_KEY="$ANTHROPIC_API_KEY"} \
        ${SERPER_API_KEY:+SERPER_API_KEY="$SERPER_API_KEY"} "$@"
}

prepare() {
    repo=$(cd "$(dirname "$0")/.." && pwd)
    demo=$(mktemp -d /tmp/thrifty-demo.XXXXXX)
    mkdir "$demo/home" "$demo/bin"
    for tool in claude uv; do
        found=$(command -v "$tool") || { echo "error: $tool not found" >&2; exit 1; }
        ln -s "$found" "$demo/bin/$tool"
    done
    git clone --quiet "$repo" "$demo/thrifty-search"
    echo "Prepared $demo"
    echo "Before recording, run this, sign in, trust the folder, then /exit:"
    echo "  cd $demo/thrifty-search && env -i HOME=$demo/home PATH=$demo/bin:/usr/bin:/bin TERM=\$TERM claude"
    echo "Then record: $0 run $demo"
}

show() {
    printf '\n$ %s\n' "$1"
    sleep 1
}

ask() {
    show "claude -p \"$1\""
    isolated claude -p "$1" --allowedTools \
        "mcp__thrifty-search__web_search,mcp__thrifty-search__product_search"
    sleep 3
}

record() {
    demo=$1
    cd "$demo/thrifty-search"
    # the status text names the account, so it is never shown
    if [ -z "${ANTHROPIC_API_KEY:-}" ] && ! isolated claude auth status >/dev/null 2>&1; then
        echo "error: not signed in; see docs/demo.md" >&2
        exit 1
    fi
    show "./setup.sh"
    isolated ./setup.sh --yes ${SERPER_API_KEY:+--with-key}
    show "claude mcp list"
    isolated claude mcp list
    # must open pages: a direct answer, like a version, has no savings line
    ask "Search the web: who designed the Sydney Opera House?"
    ask "Use product search: what does a Kindle Paperwhite cost in the US?"
}

case "${1:-}" in
    prepare) prepare ;;
    run) [ -d "${2:-}/home" ] || usage; record "$2" ;;
    *) usage ;;
esac
