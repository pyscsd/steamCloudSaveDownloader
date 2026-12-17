from http import HTTPStatus
from tempfile import mkstemp
from types import MethodType
from filelock import FileLock
from steampy.login import LoginExecutor
from steampy import guard
from steampy.models import SteamUrl
import requests
from .err import err
from .err import err_enum
import pathlib
import os
import pickle
import getpass
import logging

logger = logging.getLogger('scsd')

def generate_one_time_code_override(p_input):
    return p_input

# Body of the original function, instead code_type set to 2 (mail)
def _update_steam_guard_mail_override(self, login_response: requests.Response) -> None:
    client_id = login_response.json()['response']['client_id']
    steamid = login_response.json()['response']['steamid']
    request_id = login_response.json()['response']['request_id']
    code_type = 2
    code = guard.generate_one_time_code(self.shared_secret)

    update_data = {'client_id': client_id, 'steamid': steamid, 'code_type': code_type, 'code': code}
    response = self._api_call(
        'POST', 'IAuthenticationService', 'UpdateAuthSessionWithSteamGuardCode', params=update_data
    )
    if response.status_code == HTTPStatus.OK:
        self._pool_sessions_steam(client_id, request_id)
    else:
        raise Exception('Cannot update Steam guard')

guard.generate_one_time_code = generate_one_time_code_override

# 2025/2/14 Hotfix
from rsa import PublicKey
from steampy.exceptions import ApiException
def _fetch_rsa_params_override(self, current_number_of_repetitions: int = 0) -> dict:
    self.session.get(SteamUrl.COMMUNITY_URL)
    request_data = {'account_name': self.username}
    response = self._api_call('GET', 'IAuthenticationService', 'GetPasswordRSAPublicKey', params=request_data)

    if response.status_code == HTTPStatus.OK and 'response' in response.json():
        key_data = response.json()['response']
        # Steam may return an empty 'response' value even if the status is 200
        if 'publickey_mod' in key_data and 'publickey_exp' in key_data and 'timestamp' in key_data:
            rsa_mod = int(key_data['publickey_mod'], 16)
            rsa_exp = int(key_data['publickey_exp'], 16)
            return {'rsa_key': PublicKey(rsa_mod, rsa_exp), 'rsa_timestamp': key_data['timestamp']}

    maximal_number_of_repetitions = 5
    if current_number_of_repetitions < maximal_number_of_repetitions:
        return self._fetch_rsa_params(current_number_of_repetitions + 1)

    raise ApiException(f'Could not obtain rsa-key. Status code: {response.status_code}')
LoginExecutor._fetch_rsa_params = _fetch_rsa_params_override

def _perform_redirects_override(self, response_dict: dict, *, timeout=None) -> None:
    parameters = response_dict.get('transfer_info')
    if parameters is None:
        raise Exception('Cannot perform redirects after login, no parameters fetched')
    for pass_data in parameters:
        pass_data['params'].update({'steamID': response_dict['steamID']})
        multipart_fields = {
            key: (None, str(value))
            for key, value in pass_data['params'].items()
        }
        self.session.post(pass_data['url'], files=multipart_fields, timeout=timeout)
LoginExecutor._perform_redirects = _perform_redirects_override

from requests import Response
def _finalize_login_override(self, *, timeout=None) -> Response:
    community_domain = SteamUrl.COMMUNITY_URL[8:]
    sessionid = self.session.cookies.get_dict(domain=community_domain)['sessionid']
    redir = f'{SteamUrl.COMMUNITY_URL}/login/home/?goto='
    files = {
        'nonce': (None, self.refresh_token),
        'sessionid': (None, sessionid),
        'redir': (None, redir)
    }
    headers = {
        'Referer': redir,
        'Origin': 'https://steamcommunity.com'
    }
    return self.session.post("https://login.steampowered.com/jwt/finalizelogin", headers=headers, files=files, timeout=timeout)
LoginExecutor._finalize_login = _finalize_login_override


class _LoginSession(requests.Session):
    def __init__(self, timeout: float | None):
        super().__init__()
        self.timeout = timeout

    def request(self, method, url, **kwargs):
        if kwargs.get('timeout') is None:
            kwargs['timeout'] = self.timeout
        return super().request(method, url, **kwargs)


class auth:
    s_session_filename = 'session.sb'
    def __init__(
        self,
        data_dir:pathlib.Path,
        two_factor_method: str):
        self.data_dir = data_dir
        self.two_factor_method = two_factor_method

    def new_session(self, username:str):
        print("This program will NOT save your credential locally")
        print(f'Username: {username}')
        password = getpass.getpass()

        if self.two_factor_method == 'mail':
            # Trigger the Steam Guard email before prompting for its code.
            with requests.Session() as session:
                try:
                    self._login_executor(username, password, '', session).login()
                except Exception:
                    pass

        print("2FA code on Steam Authenticator (Please get the 5 digits code manually)")
        code = input("2FA code (case insensitive): ")
        self.sign_in(username, password, code)
        print("Login success. Please rerun scsd to start downloading")

    def _login_executor(self, username: str, password: str, code: str, session: requests.Session):
        executor = LoginExecutor(username, password, code.strip().upper(), session)
        if self.two_factor_method == 'mail':
            executor._update_steam_guard = MethodType(_update_steam_guard_mail_override, executor)
        return executor

    def sign_in(self, username: str, password: str, code: str, *, timeout: float | None = None):
        session_path = pathlib.Path(self.get_session_path()).resolve()
        session_path.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(f"{session_path}.lock", timeout=-1 if timeout is None else timeout), _LoginSession(timeout) as session:
            session.cookies.set('steamRememberLogin', 'true')
            executor = self._login_executor(username, password, code, session)
            try:
                executor.login()
            except Exception as exc:
                raise err(err_enum.LOGIN_FAIL) from exc

            self._save_session(session_path, executor)

    def get_session_path(self):
        return os.path.join(self.data_dir, auth.s_session_filename)

    def _save_session(self, session_path: pathlib.Path, executor: LoginExecutor):
        stored_session = requests.Session()
        stored_session.cookies.update(executor.session.cookies)
        stored_executor = LoginExecutor('', '', '', stored_session)
        stored_executor.refresh_token = executor.refresh_token

        fd, name = mkstemp(dir=session_path.parent, prefix=".scsd-session-")
        temporary = pathlib.Path(name)
        try:
            with os.fdopen(fd, 'wb') as f:
                pickle.dump(stored_executor, f)
            temporary.replace(session_path)
            self.login_executor = stored_executor
        finally:
            temporary.unlink(missing_ok=True)

    def refresh_session(self, *, timeout: float | None = None):
        session_path = pathlib.Path(self.get_session_path()).resolve()
        try:
            session_path.stat()
        except FileNotFoundError as exc:
            raise err(err_enum.NO_SESSION) from exc

        with FileLock(f"{session_path}.lock", timeout=-1 if timeout is None else timeout):
            try:
                with session_path.open('rb') as f:
                    executor = pickle.load(f)
            except FileNotFoundError as exc:
                raise err(err_enum.NO_SESSION) from exc

            logger.info('Refreshing session')
            try:
                response = executor._finalize_login(timeout=timeout)
                executor._perform_redirects(response.json(), timeout=timeout)
            except Exception as exc:
                error = err(err_enum.REFRESH_FAIL)
                error.set_additional_info(" Info: " + str(exc))
                raise error from exc

            self._save_session(session_path, executor)
