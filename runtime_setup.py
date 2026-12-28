"""Developer CLI for the same verified, portable tool preparation as the GUI."""
from passenger.toolchain import install_all


def main():
    install_all(log=lambda text: print(text, flush=True))


if __name__ == "__main__":
    main()
