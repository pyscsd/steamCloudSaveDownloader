import os
import pathlib
from . import db
from . import err
from .err import err_enum
import datetime
import logging
import signal
from collections.abc import Callable
from threading import current_thread, main_thread

logger = logging.getLogger('scsd')

VersionRemoval = tuple[int, int, pathlib.Path, datetime.datetime]

class keyboard_interrupt_handler:
    def __enter__(self):
        self.signal_received = False
        self.old_handler = signal.signal(signal.SIGINT, self.handler)

    def handler(self, sig, frame):
        self.signal_received = (sig, frame)
        logger.warning('SIGINT received. Delaying to ensure consistency.')

    def __exit__(self, type, value, traceback):
        signal.signal(signal.SIGINT, self.old_handler)
        if self.signal_received:
            self.old_handler(*self.signal_received)

def key_interrupt_atomic(func):
    def wrapper(*args, **kwargs):
        if current_thread() is not main_thread():
            return func(*args, **kwargs)
        with keyboard_interrupt_handler():
            retval = func(*args, **kwargs)
        return retval
    return wrapper

class storage:
    s_version_prefix = '.scsd_'

    def __init__(self, location:str, db_:db.db):
        self.location = location
        self.db_ = db_

    def create_game_folder(self, game_name:str, app_id:int):
        db_game_dir = self.db_.get_game_dir(app_id)

        if (db_game_dir is not None):
            if os.path.isdir(os.path.join(self.location, db_game_dir)):
                return
            else:
                dir_name = db_game_dir
        else:
            dir_name = f"{app_id}"

        target_dir = os.path.join(self.location, dir_name)

        if os.path.isdir(target_dir):
            return

        try:
            os.mkdir(target_dir)
        except:
            pass

        if os.path.isdir(target_dir):
            self.db_.set_game_dir(app_id, dir_name)
            return

        # Maybe game_name contains special character fallback to app_id
        dir_name = f"{app_id}__"
        target_dir = os.path.join(self.location, dir_name)

        if os.path.isdir(target_dir):
            return

        try:
            self.db_.set_game_dir(app_id, dir_name)
            os.mkdir(target_dir)
        except:
            raise err.err(err_enum.CANNOT_CREATE_DIRECTORY)

    @staticmethod
    def get_version_suffix(version_num:int):
        if version_num == 0:
            return ""
        else:
            return storage.s_version_prefix + str(version_num)


    # Implicitly create the path if not exist
    def get_filename_location(self,
                              app_id:int,
                              filename:str,
                              file_path:str,
                              version_num:int):
        db_game_dir = self.db_.get_game_dir(app_id)

        version_suffix = self.get_version_suffix(version_num)

        path_to_save = os.path.join(self.location, db_game_dir, file_path)

        if not os.path.isdir(path_to_save):
            os.makedirs(path_to_save)

        return os.path.join(path_to_save, filename + version_suffix)

    @key_interrupt_atomic
    def increment_file_version(self,
                               app_id:int,
                               filename:str,
                               file_path:str,
                               current_max_version:int):
        db_game_dir = self.db_.get_game_dir(app_id)

        path_to_save = os.path.join(self.location, db_game_dir, file_path)

        # if db has 5 versions
        # rename
        # version 4 -> 5
        # version 3 -> 4
        # version 2 -> 3
        # version 1 -> 2
        # version 0 -> 1
        for old, new in zip(
                range(current_max_version - 2, -1, -1),
                range(current_max_version - 1, 0, -1)):
            old_version_suffix = self.get_version_suffix(old)
            new_version_suffix = self.get_version_suffix(new)

            old_name = os.path.join(path_to_save, filename + old_version_suffix)
            new_name = os.path.join(path_to_save, filename + new_version_suffix)

            old_file_info = os.stat(old_name)
            old_mtime = old_file_info.st_mtime
            os.rename(old_name, new_name)
            os.utime(new_name, (old_mtime, old_mtime))

    # Move current version 0 to 1, 1 to 2, etc
    # Should be done before download file

    @key_interrupt_atomic
    def rotate_file(self, app_id:int, filename:str, file_path:str, file_id:int, newest_file_time: datetime.datetime):
        num_of_version = self.db_.update_file_update_time_to_now(file_id, newest_file_time)
        self.increment_file_version(app_id, filename, file_path, num_of_version)

    @key_interrupt_atomic
    def remove_outdated(self,
                        app_id:int,
                        filename:str,
                        file_path:str,
                        file_id:int):
        outdated_version_num = self.db_.remove_outdated_file(file_id)

        db_game_dir = self.db_.get_game_dir(app_id)
        path_to_save = os.path.join(self.location, db_game_dir, file_path)

        if outdated_version_num is None:
            return

        for version_num_tup in outdated_version_num:
            version_suffix = self.get_version_suffix(version_num_tup[0])
            logger.info(f"Remove rotated file {filename + version_suffix}")
            try:
                os.remove(os.path.join(path_to_save, filename + version_suffix))
            except:
                e = err.err(err_enum.CANNOT_REMOVE_OUTDATED)
                e.set_additional_info(filename + version_suffix)
                e.log()

    def compact(
        self, app_ids: list[int], *, confirm: Callable[[str, list[VersionRemoval]], bool] | None = None
    ) -> int:
        preview = []
        versions_to_remove: list[VersionRemoval] = []
        save_root = pathlib.Path(self.location).resolve()
        for app_id, game_name in sorted(self.db_.get_stored_game_names(app_ids)):
            game_dir = self.db_.get_game_dir(app_id)
            if game_dir is None:
                continue

            latest_paths = {}
            for file_id, filename, file_path in self.db_.get_files_info_by_appid(app_id):
                path = save_root / game_dir / file_path / filename
                latest_paths[file_id] = path.parent.resolve() / path.name
            current_paths = set(latest_paths.values())
            game_preview = []

            for file_id, latest in latest_paths.items():
                versions = self.db_.get_file_version_by_file_id(file_id)
                older_versions = [(date, number) for date, number in reversed(versions) if number > 0]
                if not older_versions:
                    continue

                if not latest.is_relative_to(save_root):
                    logger.warning(f"Skipping save outside the save directory: {latest}")
                    continue
                if versions[0][1] != 0 or not latest.is_file() or latest.is_symlink():
                    logger.warning(f"Skipping {latest} because its latest version is unavailable")
                    continue

                # Removing the oldest version first preserves consecutive version numbers on failure.
                removals = [
                    (date, number, latest.with_name(latest.name + self.get_version_suffix(number)))
                    for date, number in older_versions
                ]
                if any(path in current_paths for _, _, path in removals):
                    logger.warning(f"Skipping {latest} because a backup path is also a current save")
                    continue

                older_count = len(removals)
                label = "older version" if older_count == 1 else "older versions"
                game_preview.extend((
                    f"  {latest}",
                    f"    Keep: {versions[0][0]}",
                    f"    Remove: {older_count} {label}",
                ))
                versions_to_remove.extend((file_id, number, path, date) for date, number, path in removals)

            if game_preview:
                preview.append(f"{game_name} ({app_id}):\n" + "\n".join(game_preview))

        count = len(versions_to_remove)
        text = "\n\n".join(preview) if count else "No older save versions to remove."
        if confirm is None:
            print(text)
            if not count:
                return 0
            try:
                answer = input(f"Remove {count} older save version(s)? [y/n] ")
            except EOFError:
                answer = "n"
            if answer.strip().lower() != "y":
                print("Compaction cancelled.")
                return 0
        elif not confirm(text, versions_to_remove) or not count:
            return 0

        for file_id, version_num, path, _ in versions_to_remove:
            self.remove_older_version(file_id, version_num, path)
        if confirm is None:
            print(f"Removed {count} older save version(s).")
        return count

    @key_interrupt_atomic
    def remove_older_version(self, file_id: int, version_num: int, path: pathlib.Path):
        with self.db_.con:
            self.db_.delete_older_version(file_id, version_num)
            try:
                path.unlink(missing_ok=True)
            except OSError as exception:
                error = err.err(err_enum.CANNOT_REMOVE_OUTDATED)
                error.set_additional_info(str(exception))
                raise error from exception
