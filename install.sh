#!/usr/bin/env bash
# Vanilla first-time installer for macOS and Linux.
#
#   bash <(curl -fsSL https://raw.githubusercontent.com/Cook1eMonster/vanilla/main/install.sh)
#
# Checks what Vanilla needs, shows what is missing, and installs it only after you say yes.
# Every installer used below is the vendor's own, from the vendor's own address.
#
#   --check        only report what is installed and what is missing; change nothing
#   --yes          do not ask before installing
#   --dir PATH     where to put Vanilla (default: ~/vanilla)
#   --dev          developer mode: if Vanilla later fails to start, its shortcut offers to open
#                  Claude on Vanilla's own code (for whoever maintains Vanilla; off by default)

set -u

REPO_URL="${VANILLA_REPO_URL:-https://github.com/Cook1eMonster/vanilla.git}"
TARGET="${VANILLA_DIR:-$HOME/vanilla}"
CHECK_ONLY=0
ASSUME_YES=0
DEV_MODE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --check) CHECK_ONLY=1 ;;
    --yes | -y) ASSUME_YES=1 ;;
    --dev) DEV_MODE=1 ;;
    --dir)
      shift
      TARGET="${1:?--dir needs a folder}"
      ;;
    -h | --help)
      sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "Unknown option: $1 (try --help)"
      exit 2
      ;;
  esac
  shift
done

OS="$(uname -s)"
case "$OS" in
  Darwin | Linux) ;;
  *)
    echo "This installer is for macOS and Linux. On Windows, run install.ps1 in PowerShell."
    exit 2
    ;;
esac

# Tools installed for the current user land here; make them visible to the rest of this script.
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

have() { command -v "$1" >/dev/null 2>&1; }
say() { printf '%s\n' "$*"; }

ask() {
  # ask "Question" default(y|n) -> 0 for yes. Reads the keyboard even when the script is piped in.
  local question="$1" default="${2:-y}" reply=""
  if [ "$ASSUME_YES" -eq 1 ]; then return 0; fi
  if [ ! -r /dev/tty ]; then
    [ "$default" = "y" ]
    return
  fi
  if [ "$default" = "y" ]; then
    printf '%s [Y/n] ' "$question" >/dev/tty
  else
    printf '%s [y/N] ' "$question" >/dev/tty
  fi
  read -r reply </dev/tty || reply=""
  reply="${reply:-$default}"
  case "$reply" in y | Y | yes | YES) return 0 ;; *) return 1 ;; esac
}

has_git() {
  if [ "$OS" = "Darwin" ]; then
    # On a new Mac `git` is a stub that only opens an install window: ask the system instead.
    xcode-select -p >/dev/null 2>&1 && have git
  else
    have git
  fi
}
has_claude() { have claude || [ -x "$HOME/.local/bin/claude" ]; }

linux_pm() {
  for pm in apt-get dnf pacman; do
    if have "$pm"; then
      echo "$pm"
      return
    fi
  done
  echo manual
}

# ---------------------------------------------------------------------------
# 1. What is here, what is missing
# ---------------------------------------------------------------------------
MISSING=""
report() { # name, present(0|1), what it is for, required|optional
  if [ "$2" -eq 1 ]; then
    printf '  %-12s ready     %s\n' "$1" "$3"
  else
    printf '  %-12s MISSING   %s (%s)\n' "$1" "$3" "$4"
    MISSING="$MISSING $1"
  fi
}

say "Vanilla needs:"
has_git && G=1 || G=0
have uv && U=1 || U=0
has_claude && C=1 || C=0
have gh && H=1 || H=0
have curl && K=1 || K=0
report git "$G" "saves and fetches your work" required
report uv "$U" "installs and runs Vanilla" required
report claude "$C" "Claude Code, the AI assistant" required
report gh "$H" "GitHub sign-in, needed for the GPU Librarian" optional

if [ "$CHECK_ONLY" -eq 1 ]; then
  if [ -d "$TARGET/.git" ]; then say "  Vanilla      ready     in $TARGET"; else say "  Vanilla      MISSING   would go in $TARGET"; fi
  [ "$G" -eq 1 ] && [ "$U" -eq 1 ] && [ "$C" -eq 1 ]
  exit $?
fi

if [ "$K" -eq 0 ]; then
  say "curl is not installed, and the installers need it. Install curl, then run this again."
  exit 1
fi

if [ -n "$MISSING" ]; then
  say ""
  if ! ask "Install what is missing now?" y; then
    say "Nothing was installed."
    exit 1
  fi
fi

# ---------------------------------------------------------------------------
# 2. Install what is missing
# ---------------------------------------------------------------------------
if [ "$G" -eq 0 ]; then
  if [ "$OS" = "Darwin" ]; then
    say ""
    say "git comes with Apple's Command Line Tools. A window is opening: click Install,"
    say "wait for it to finish (a few minutes), then run this installer again."
    xcode-select --install >/dev/null 2>&1 || true
    exit 3
  fi
  case "$(linux_pm)" in
    apt-get) sudo apt-get update && sudo apt-get install -y git ;;
    dnf) sudo dnf install -y git ;;
    pacman) sudo pacman -S --noconfirm git ;;
    *)
      say "Install git with your system's package manager, then run this again."
      exit 1
      ;;
  esac
  has_git || { say "git could not be installed."; exit 1; }
fi

if [ "$U" -eq 0 ]; then
  say ""
  say "Installing uv (from astral.sh)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  have uv || { say "uv could not be installed. See https://docs.astral.sh/uv/"; exit 1; }
fi

if [ "$C" -eq 0 ]; then
  say ""
  say "Installing Claude Code (from claude.ai)..."
  curl -fsSL https://claude.ai/install.sh | bash
  has_claude || say "Claude Code could not be installed. You can do it later: https://code.claude.com/docs/en/setup"
fi

if [ "$H" -eq 0 ]; then
  say ""
  if [ "$OS" = "Darwin" ]; then
    if ! have brew && ask "GitHub's tool needs Homebrew, which asks for this Mac's password. Install Homebrew?" n; then
      /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
      export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
    fi
    if have brew; then brew install gh; fi
  else
    case "$(linux_pm)" in
      apt-get) sudo apt-get install -y gh ;;
      dnf) sudo dnf install -y gh ;;
      pacman) sudo pacman -S --noconfirm github-cli ;;
    esac
  fi
  have gh || say "GitHub's tool was not installed. Everything works without it except the GPU Librarian."
fi

# ---------------------------------------------------------------------------
# 3. Vanilla itself
# ---------------------------------------------------------------------------
say ""
if [ -d "$TARGET/.git" ]; then
  say "Vanilla is already in $TARGET (run 'vanilla update' there to get the latest version)."
else
  say "Downloading Vanilla into $TARGET..."
  git clone --quiet "$REPO_URL" "$TARGET" || { say "Could not download Vanilla."; exit 1; }
fi

cd "$TARGET" || exit 1
if [ "$DEV_MODE" -eq 1 ]; then
  # Written here, as a plain file, so it is in place even if a later step fails.
  mkdir -p "${VANILLA_HOME:-$HOME/.vanilla}" && : >"${VANILLA_HOME:-$HOME/.vanilla}/dev-mode"
fi
say "Installing Vanilla's own packages..."
uv sync || { say "Vanilla's packages could not be installed."; exit 1; }
uv run vanilla shortcut || say "The Desktop shortcut could not be created. Run 'uv run vanilla shortcut' in $TARGET later."

say ""
say "Done. Double-click Vanilla on your Desktop to start."
if have gh && ! gh auth status >/dev/null 2>&1; then
  say "One more step for the GPU Librarian: run 'gh auth login' once to sign in to GitHub."
fi
