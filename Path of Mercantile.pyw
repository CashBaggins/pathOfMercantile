"""Optional windowed entry point. No shortcut or startup registration."""
from runpy import run_module

if __name__ == "__main__":
    run_module("launcher", run_name="__main__")

