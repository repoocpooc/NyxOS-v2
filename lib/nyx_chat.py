"""nyx chat — an ongoing conversation with the local model.

Commands inside the chat:  /help  /reset  /think  /exit   (Ctrl-C stops an answer)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nyx_llm  # noqa: E402

try:
    import readline  # noqa: F401  arrow keys and input history, if available
except ImportError:
    pass

SYSTEM = ("You are Nyx, a concise assistant running locally on the user's phone. "
          "You have no internet access. If you are not sure, say so.")
HELP = ("/reset  forget this conversation\n"
        "/think  turn reasoning mode on or off (slower, better on hard questions)\n"
        "/exit   quit (Ctrl-D also works; Ctrl-C stops an answer)")


def main(argv):
    system = SYSTEM
    if len(argv) >= 2 and argv[0] == "--system":
        system = argv[1]
    state = nyx_llm.status()
    if state != "READY":
        print(f"model server is {state}. Start it with: nyx llm start", file=sys.stderr)
        return 1
    session = nyx_llm.Session(system, max_tokens=1024)
    think = False
    print("nyx chat. /help for commands.")
    while True:
        try:
            line = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not line:
            continue
        if line in ("/exit", "/quit"):
            return 0
        if line == "/help":
            print(HELP); continue
        if line == "/reset":
            session.reset(); print("(conversation cleared)"); continue
        if line == "/think":
            think = not think; print(f"(thinking {'on' if think else 'off'})"); continue
        print("nyx> ", end="", flush=True)
        started = False
        try:
            for piece in session.stream(line, think=think):
                if not started:
                    piece = piece.lstrip()
                    started = bool(piece)
                print(piece, end="", flush=True)
            print()
        except KeyboardInterrupt:
            print("\n(stopped; that question was not kept)")
        except nyx_llm.LLMError as e:
            print(f"\nnyx: {e}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
