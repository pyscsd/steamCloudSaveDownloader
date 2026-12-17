import argparse
from pathlib import Path

from ..config import Defaults, config
from ..err import err


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the SCSD backup browser and API.")
    parser.add_argument("-f", "--config", type=Path, help="SCSD configuration file")
    parser.add_argument("--port", type=int, default=8000, help="HTTP port (default: %(default)s)")
    args = parser.parse_args()

    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    save_dir = Defaults["General"]["save_dir"][1]
    two_factor_method = Defaults["General"]["2fa"][1]
    if args.config is not None:
        if not args.config.is_file():
            parser.error(f"Config file does not exist: {args.config}")
        try:
            general = config(args.config).get_conf()["General"]
            save_dir = general["save_dir"]
            two_factor_method = general["2fa"]
        except err as exc:
            parser.error(exc.get_msg())

    try:
        import uvicorn

        from .app import create_app
    except ModuleNotFoundError as exc:
        if exc.name not in {"fastapi", "uvicorn"}:
            raise
        parser.exit(1, 'Install web support with pip install "scsd[web]".\n')

    app = create_app(save_dir, config_path=args.config, two_factor_method=two_factor_method)
    uvicorn.run(app, host="0.0.0.0", port=args.port)


if __name__ == "__main__":
    main()
