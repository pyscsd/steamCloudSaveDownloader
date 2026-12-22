import argparse
import os
import pathlib
import logging
from .notifier import notifier
from . import config
from . import ver
from .auto_exclude import inactivity_cutoff

class args:
    def __init__(self):
        self.parser = argparse.ArgumentParser(
            formatter_class=argparse.ArgumentDefaultsHelpFormatter)

        self.parser.add_argument(
            "-f",
            metavar="conf",
            dest="conf",
            type=self.is_file,
            default="",
            help="Path to config file. If given, use the settings and the command arguments will override if same option is specified as well"
        )

        self.parser.add_argument(
            "-a",
            metavar="username",
            type=str,
            dest="auth",
            help="Save authentication"
        )

        self.parser.add_argument(
            "-v",
            "--version",
            dest="version",
            action='version',
            version='%(prog)s-{version}'.format(version=ver.__version__)
        )

        self.parser.add_argument(
            "-d",
            metavar="save_dir",
            dest="save_dir",
            type=str,
            default=config.Defaults['General']['save_dir'][1],
            help="Directory to save the downloaded saves and db"
        )

        self.parser.add_argument(
            "-r",
            metavar="rotation_count",
            dest="rotation",
            type=self.is_positive_int,
            default=config.Defaults['Rotation']['rotation'][1],
            help="The amount of version for each file to keep"
        )

        self.parser.add_argument(
            "-l",
            metavar="log_level",
            dest="log_level",
            type=int,
            default=config.Defaults['Log']['log_level'][1],
            help="How detail should the log be"
        )

        self.parser.add_argument(
            "-s",
            nargs="?",
            metavar="[app_id1,app_id2,...]",
            dest="stored",
            type=self.is_int_list, # TODO array type
            default=[-1],
            help="Show the files saved locally"
        )

        self.parser.add_argument(
            "-c",
            "--compact",
            metavar="APPID[,APPID...]|all",
            type=self.compact_targets,
            help="Preview and remove older local saves for the selected games, keeping the latest version of each file"
        )

        self.parser.add_argument("-i", "--ipc", action="store_true", help=argparse.SUPPRESS)
        self.parser.add_argument(
            "-z", "--auto-exclude", metavar="PERIOD", type=self.exclusion_cutoff,
            help="Preview and exclude games with older saves, using -f to save changes (10d, 2w, or 3m)",
        )

    def convert_log_level(level:int):
        if (level == 0):
            return logging.ERROR
        elif (level == 1):
            return logging.WARNING
        elif (level == 2):
            return logging.INFO
        else:
            return logging.DEBUG

    def parse(self, raw_args):
        parsed_args = self.parser.parse_args(raw_args)
        if parsed_args.compact is not None and (parsed_args.auth or parsed_args.stored != [-1]):
            self.parser.error("--compact cannot be combined with -a or -s")
        if parsed_args.auto_exclude is not None:
            if parsed_args.auth or parsed_args.stored != [-1] or parsed_args.compact is not None:
                self.parser.error("--auto-exclude cannot be combined with -a, -s, or --compact")
            if parsed_args.conf is None:
                self.parser.error("--auto-exclude requires -f with the configuration file to update")
        return vars(parsed_args)

    @staticmethod
    def exclusion_cutoff(age):
        try:
            return inactivity_cutoff(age)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(str(exc)) from exc

    def compact_targets(self, arg):
        if arg.strip().lower() == "all":
            return []
        app_ids = self.is_int_list(arg)
        if any(app_id <= 0 for app_id in app_ids):
            raise argparse.ArgumentTypeError("AppIDs must be positive integers")
        return list(dict.fromkeys(app_ids))

    def is_file(self, arg):
        if len(arg) == 0:
            return None
        if os.path.isfile(arg):
            return pathlib.Path(arg)
        else:
            self.parser.error(f"The config file '{arg}' does not exist.")

    def is_path(self, arg):
        if os.path.isdir(arg):
            return pathlib.Path(arg)
        else:
            self.parser.error(f"The directory '{arg}' does not exist.")

    def is_int_list(self, arg):
        tokens = arg.split(',')
        try:
            return [int(token) for token in tokens]
        except:
            self.parser.error(f"The appid list '{arg}' is invalid. Should be 'app_id1,app_id2,...'")

    def is_positive_int(self, arg):
        if int(arg) > 0:
            return int(arg)
        else:
            self.parser.error(f"The rotation count should be greater than 0")
