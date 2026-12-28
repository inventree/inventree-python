# -*- coding: utf-8 -*-

"""
The inventree_api module handles low level requests and authentication
with the InvenTree database server.
"""

import json
import logging
import os
from urllib.parse import urljoin, urlparse

import requests
from requests.auth import HTTPBasicAuth
from requests.exceptions import Timeout

logger = logging.getLogger('inventree')


class InvenTreeAPI(object):
    """
    Basic class for performing Inventree API requests.
    """

    MIN_SUPPORTED_API_VERSION = 206

    # Servers older than this do not provide the 'auth/v1/' login endpoints
    MIN_SESSION_LOGIN_API_VERSION = 314

    @staticmethod
    def getMinApiVersion():
        """
        Return the minimum supported API version
        """

        return InvenTreeAPI.MIN_SUPPORTED_API_VERSION

    def __init__(self, host=None, **kwargs):
        """ Initialize class with initial parameters

        Args:
            base_url - Base URL for the InvenTree server, including port (if required)
                       e.g. "http://inventree.server.com:8000"

        kwargs:
            username - Login username
            password - Login password
            token - Authentication token (if provided, username/password are ignored)
            token-name - Name of the token to use (default = 'inventree-python-client')
            use_token_auth - Use token authentication? (default = True)
                             If False, requests are authenticated with a login session instead
            verbose - Print extra debug messages (default = False)
            strict - Enforce strict HTTPS certificate checking (default = True)
            timeout - Set timeout to use (in seconds). Default: 10
            proxies - Definition of proxies as a dict (defaults to an empty dict)

        If a token is not provided, the username and password are used to log in to the server,
        and (unless use_token_auth is False) to request a token for subsequent requests.
        Accounts which require multi-factor authentication must provide a token.

        Login details can be specified using environment variables, rather than being provided as arguments:
            INVENTREE_API_HOST - Host address e.g. "http://inventree.server.com:8000"
            INVENTREE_API_USERNAME - Username
            INVENTREE_API_PASSWORD - Password
            INVENTREE_API_TOKEN - User access token
            INVENTREE_API_TIMEOUT - Timeout value, in seconds
        """

        self.setHostName(host or os.environ.get('INVENTREE_API_HOST', None))

        # Check for environment variables
        self.username = kwargs.get('username', os.environ.get('INVENTREE_API_USERNAME', None))
        self.password = kwargs.get('password', os.environ.get('INVENTREE_API_PASSWORD', None))
        self.token = kwargs.get('token', os.environ.get('INVENTREE_API_TOKEN', None))
        self.token_name = kwargs.get('token_name', os.environ.get('INVENTREE_API_TOKEN_NAME', 'inventree-python-client'))
        self.timeout = kwargs.get('timeout', os.environ.get('INVENTREE_API_TIMEOUT', 10))
        self.proxies = kwargs.get('proxies', dict())
        self.strict = bool(kwargs.get('strict', True))

        self.use_token_auth = kwargs.get('use_token_auth', True)
        self.verbose = kwargs.get('verbose', False)

        # Basic authentication details (only used for legacy servers)
        self.auth = None

        # Session cookies, provided by the server after a successful login
        self.cookies = None

        self.connected = False

        if kwargs.get('connect', True):
            self.connect()

    def setHostName(self, host: str):
        """Validate that the provided base URL is valid"""

        if host is None:
            raise AttributeError("InvenTreeAPI initialized without providing host address")

        # Ensure that the provided URL is valid
        url = urlparse(host)

        if not url.scheme:
            raise Exception(f"Host '{host}' supplied without valid scheme")

        if not url.netloc or not url.hostname:
            raise Exception(f"Host '{host}' supplied without valid hostname")

        # Check if the path is provided with '/api/' at the end
        ps = [el for el in url.path.split('/') if len(el) > 0]

        if len(ps) > 0 and ps[-1] == 'api':
            ps = ps[:-1]

        path = '/'.join(ps)

        # Re-construct the URL as required
        self.base_url = f"{url.scheme}://{url.netloc}/{path}"

        if not self.base_url.endswith('/'):
            self.base_url += '/'

        # Re-construct the API URL as required
        self.api_url = urljoin(self.base_url, 'api/')

    def connect(self):
        """Attempt a connection to the server"""

        logger.info(f"Connecting to server: {self.base_url}")

        self.connected = False

        # Check if the server is there
        try:
            self.connected = self.testServer()
        except Timeout as e:
            # Send the Timeout error further
            raise e
        except Exception:
            raise ConnectionRefusedError("Could not connect to InvenTree server")

        # If a token is available, there is no need to log in
        has_token = bool(self.use_token_auth and self.token)

        if not has_token:
            self.login()

        if not self.testAuth():
            raise ConnectionError("Authentication at InvenTree server failed")

        if self.use_token_auth and not has_token:
            # The login session is not required once a token has been issued
            if self.requestToken():
                self.logout()

    def login(self):
        """Log in to the server, using the provided username and password.

        On success, the session cookies are stored and used to authenticate subsequent requests.

        Raises:
            ConnectionError: If the login attempt was not successful
        """

        self.auth = None
        self.cookies = None

        if not self.username or not self.password:
            raise ConnectionError("Authentication at InvenTree server failed: supply either a token, or a username and password")

        if self.api_version < self.MIN_SESSION_LOGIN_API_VERSION:
            # Legacy servers do not provide a login endpoint, but always support basic auth
            self.auth = HTTPBasicAuth(self.username, self.password)
            return

        logger.info("Logging in to InvenTree server...")

        options = {
            'timeout': self.timeout,
            'proxies': self.proxies,
            'verify': self.strict,
        }

        with requests.Session() as session:
            # Requesting the session status causes the server to issue a CSRF cookie
            # Note: The server returns a 401 status here, as we are not logged in yet
            response = session.get(self.constructApiUrl('auth/v1/auth/session'), **options)

            # The server may have redirected us (e.g. from http to https).
            # Follow this for the login request, but never send the password to a different host,
            # or downgrade to an insecure connection
            origin = urlparse(self.base_url)
            target = urlparse(response.url)

            if target.hostname != origin.hostname or (origin.scheme == 'https' and target.scheme != 'https'):
                raise ConnectionError(f"Authentication at InvenTree server failed: unexpected redirect to '{target.scheme}://{target.netloc}'")

            response = session.post(
                urljoin(response.url, 'login'),
                json={
                    'username': self.username,
                    'password': self.password,
                },
                headers=self._csrfHeaders(session.cookies, response.url),
                allow_redirects=False,
                **options
            )

            error = self._getLoginError(response)

            if error:
                logger.error(f"Login failed: {error}")
                raise ConnectionError(f"Authentication at InvenTree server failed: {error}")

            self.cookies = session.cookies

    def logout(self):
        """End the current login session (if there is one).

        Any token which has been issued by the server remains valid.
        """

        cookies = self.cookies

        self.auth = None
        self.cookies = None

        if not cookies:
            return

        url = self.constructApiUrl('auth/v1/auth/session')

        try:
            # Note: The server returns a 401 status if the logout was successful
            response = requests.delete(
                url,
                cookies=cookies,
                headers=self._csrfHeaders(cookies, url),
                timeout=self.timeout,
                proxies=self.proxies,
                verify=self.strict,
            )
        except requests.exceptions.RequestException as e:
            logger.warning(f"Error logging out: {str(type(e))}")
            return

        if response.status_code not in [200, 401]:
            logger.warning(f"Unexpected response when logging out: {response.status_code}")

    @staticmethod
    def _csrfHeaders(cookies, referer: str) -> dict:
        """Return the headers required to make an 'unsafe' request with a login session."""

        return {
            'X-CSRFToken': cookies.get('csrftoken', default=''),
            # Required by the server for https connections
            'Referer': referer,
        }

    @staticmethod
    def _getLoginError(response):
        """Return a description of why a login attempt failed, or None if it was successful."""

        try:
            body = response.json()
        except ValueError:
            body = None

        if not isinstance(body, dict):
            body = {}

        data = body.get('data') or {}
        meta = body.get('meta') or {}

        if response.status_code == 200 and meta.get('is_authenticated'):
            return None

        if response.status_code == 429:
            return "too many login attempts - try again later, or use a token"

        # Further steps may be required to complete the login
        for flow in data.get('flows') or []:
            if flow.get('is_pending'):
                if str(flow.get('id')).startswith('mfa_'):
                    return "multi-factor authentication is required for this account - use a token instead"

                return f"additional login step required ('{flow.get('id')}')"

        messages = [str(e['message']) for e in body.get('errors') or [] if e.get('message')]

        return ' '.join(messages) or f"server returned status code {response.status_code}"

    def _getAuthOptions(self) -> dict:
        """Return the 'requests' options which authenticate a request to the server."""

        if self.use_token_auth and self.token:
            return {
                'headers': {'AUTHORIZATION': f'Token {self.token}'},
                'auth': None,
                'cookies': None,
            }

        return {
            'headers': self._csrfHeaders(self.cookies, self.base_url) if self.cookies else {},
            'auth': self.auth,
            'cookies': self.cookies,
        }

    def constructApiUrl(self, endpoint_url: str) -> str:
        """Construct an API endpoint URL based on the provided API URL.

        Arguments:
            endpoint_url: The particular API endpoint (everything after "/api/")

        Returns: A fully qualified URL for the subsequent request
        """

        return urljoin(self.api_url, endpoint_url)

    def testAuth(self):
        """
        Checks if the set user credentials or the used token
        are valid and raises an exception if not.
        """
        logger.info("Checking InvenTree user credentials")

        if not self.connected:
            logger.fatal("InvenTree server is not connected. Skipping authentication check")
            return False

        try:
            response = self.get('user/me/')
        except requests.exceptions.HTTPError as e:
            logger.fatal(f"Authentication error: {str(type(e))}")
            return False
        except Exception as e:
            logger.fatal(f"Unhandled server error: {str(type(e))}")
            # Re-throw the exception
            raise e

        # set user_name if not initially set
        if not self.username:
            self.username = response['username']

        return True

    def testServer(self):
        """
        Check to see if the server is present.
        The InvenTree server provides a simple endpoint at /api/
        which contains some simple data (and does not require authentication)
        """

        self.server_details = None

        logger.info("Checking InvenTree server connection...")

        try:
            response = requests.get(
                self.api_url,
                timeout=self.timeout,
                proxies=self.proxies,
                verify=self.strict
            )
        except requests.exceptions.ConnectionError as e:
            logger.fatal(f"Server connection error: {str(type(e))}")
            return False
        except Exception as e:
            logger.fatal(f"Unhandled server error: {str(type(e))}")
            # Re-throw the exception
            raise e

        if response.status_code != 200:
            raise requests.exceptions.RequestException(f"Error code from server: {response.status_code} - {response.text}")

        # Record server details
        self.server_details = json.loads(response.text)

        logger.info(f"InvenTree server details: {response.text}")

        # The details provided by the server should include some specific data:
        server_name = str(self.server_details.get('server', ''))

        if not server_name.lower() == 'inventree':
            logger.warning(f"Server returned strange response (expected 'InvenTree', found '{server_name}')")

        api_version = self.server_details.get('apiVersion', '1')

        try:
            api_version = int(api_version)
        except ValueError:
            raise ValueError(f"Server returned invalid API version: '{api_version}'")

        if api_version < InvenTreeAPI.getMinApiVersion():
            raise ValueError(f"Server API version ({api_version}) is older than minimum supported API version ({InvenTreeAPI.getMinApiVersion()})")

        # Store the server API version
        self.api_version = api_version

        return True

    def requestToken(self):
        """ Return authentication token from the server """

        if not self.username or not self.password:
            raise AttributeError('Supply username and password to request token')

        logger.info("Requesting auth token from server...")

        if not self.connected:
            logger.fatal("InvenTree server is not connected. Skipping token request")
            return False

        # Request an auth token from the server
        if self.api_version < 490:
            token_url = 'user/token/'
        else:
            token_url = 'user/me/token/'
        try:
            response = self.get(
                token_url,
                params={
                    'name': self.token_name,
                }
            )
        except Exception as e:
            logger.error(f"Error requesting token: {str(type(e))}")
            return None

        if 'token' not in response:
            logger.error(f"Token not returned by server: {response}")
            return None

        self.token = response['token']

        logger.info("Received authentication token from server")

        return self.token

    def request(self, url: str, **kwargs):
        """ Perform a URL request to the Inventree API """

        if not self.connected:
            # If we have not established a connection to the server yet, attempt now
            self.connect()

        api_url = self.constructApiUrl(url)

        data = kwargs.get('data', kwargs.get('json', {}))
        files = kwargs.get('files', {})
        params = kwargs.get('params', {})
        headers = kwargs.get('headers', {})
        proxies = kwargs.get('proxies', self.proxies)

        search_term = kwargs.pop('search', None)

        if search_term is not None:
            params['search'] = search_term

        # Use provided HTTP method
        method = kwargs.get('method', 'get')

        methods = {
            'GET': requests.get,
            'POST': requests.post,
            'PUT': requests.put,
            'PATCH': requests.patch,
            'DELETE': requests.delete,
            'OPTIONS': requests.options,
        }

        if method.upper() not in methods.keys():
            logger.error(f"Unknown request method '{method}'")
            return None

        method = method.upper()

        payload = {
            'params': params,
            'timeout': kwargs.get('timeout', self.timeout),
        }

        auth_options = self._getAuthOptions()

        headers.update(auth_options['headers'])

        payload['headers'] = headers
        payload['auth'] = auth_options['auth']
        payload['proxies'] = proxies

        # If we are providing files, we cannot upload as a 'json' request
        if files:
            payload['data'] = data
            payload['files'] = files
        else:
            payload['json'] = data

        # Enforce strict HTTPS certificate checking?
        payload['verify'] = self.strict

        # Debug request information
        logger.debug("Sending Request:")
        logger.debug(f" - URL: {method} {api_url}")

        for item, value in payload.items():
            logger.debug(f" - {item}: {value}")

        # Session cookies are added here so that they are not written to the log
        payload['cookies'] = auth_options['cookies']

        # Send request to server!
        try:
            response = methods[method](api_url, **payload)
        except Timeout as e:
            # Re-throw Timeout, and add a message to the log
            logger.critical(f"Server timed out during api.request - {method} @ {api_url}. Timeout {payload['timeout']} s.")
            raise e
        except Exception as e:
            # Re-thrown any caught errors, and add a message to the log
            logger.critical(f"Error at api.request - {method} @ {api_url}")
            raise e

        if response is None:
            logger.error(f"Null response - {method} '{api_url}'")
            return None

        logger.info(f"Request: {method} {api_url} - {response.status_code}")

        # Detect invalid response codes
        # Anything 300+ is 'bad'
        if response.status_code >= 300:

            detail = {
                'detail': 'Error occurred during API request',
                'url': api_url,
                'method': method,
                'status_code': response.status_code,
                'body': response.text,
            }

            if headers:
                detail['headers'] = headers

            if params:
                detail['params'] = params

            if files:
                detail['files'] = files

            if data:
                detail['data'] = data

            raise requests.exceptions.HTTPError(detail)

        # A delete request won't return JSON formatted data (ignore further checks)
        if method == 'DELETE':
            return response

        ctype = response.headers.get('content-type')

        # An API request must respond in JSON format
        if not ctype == 'application/json':
            raise requests.exceptions.InvalidJSONError(
                f"'Response content-type is not JSON - '{api_url}' - '{ctype}'"
            )

        return response

    def delete(self, url: str, **kwargs):
        """ Perform a DELETE request. Used to remove a record in the database.

        """

        headers = kwargs.get('headers', {})

        response = self.request(url, method='delete', headers=headers, **kwargs)

        if response is None:
            return None

        if response.status_code not in [204]:
            logger.error(f"DELETE request failed at '{url}' - {response.status_code}")

        logger.debug(f"DELETE request at '{url}' returned: {response.status_code} {response.text}")

        return response

    def post(self, url: str, data: dict, **kwargs):
        """ Perform a POST request. Used to create a new record in the database.

        Args:
            url - API endpoint URL
            data - JSON data to create new object
            files - Dict of file attachments
        """

        params = {
            'format': kwargs.pop('format', 'json')
        }

        response = self.request(
            url,
            json=data,
            method='post',
            params=params,
            **kwargs
        )

        if response is None:
            logger.error(f"PATCH returned null response at '{url}'")
            return None

        if response.status_code not in [200, 201]:
            logger.error(f"PATCH request failed at '{url}' - {response.status_code}")
            return None

        try:
            data = json.loads(response.text)
        except json.decoder.JSONDecodeError:
            logger.error(f"Error decoding JSON response - '{url}'")
            return None

        return data

    def patch(self, url: str, data: dict, **kwargs):
        """
        Perform a PATCH request.

        Args:
            url - API endpoint URL
            data - JSON data
            files - optional FILES struct
        """

        params = {
            'format': kwargs.pop('format', 'json')
        }

        response = self.request(
            url,
            json=data,
            method='patch',
            params=params,
            **kwargs
        )

        if response is None:
            logger.error(f"PATCH returned null response at '{url}'")
            return None

        if response.status_code not in [200, 201]:
            logger.error(f"PATCH request failed at '{url}' - {response.status_code}")
            return None

        try:
            data = json.loads(response.text)
        except json.decoder.JSONDecodeError:
            logger.error(f"Error decoding JSON response - '{url}'")
            return None

        return data

    def put(self, url: str, data: dict, **kwargs):
        """
        Perform a PUT request. Used to update existing records in the database.

        Args:
            url - API endpoint URL
            data - JSON data to PUT
        """

        params = {
            'format': kwargs.pop('format', 'json')
        }

        response = self.request(
            url,
            json=data,
            method='put',
            params=params,
            **kwargs
        )

        if response is None:
            return None

        if response.status_code not in [200, 201]:
            logger.error(f"PUT request failed at '{url}' - {response.status_code}")
            return None

        try:
            data = json.loads(response.text)
        except json.decoder.JSONDecodeError:
            logger.error(f"Error decoding JSON response - '{url}'")
            return None

        return data

    def get(self, url: str, **kwargs):
        """ Perform a GET request.

        For argument information, refer to the 'request' method
        """

        response = self.request(url, method='get', **kwargs)

        # No response returned
        if response is None:
            return None

        try:
            data = json.loads(response.text)
        except json.decoder.JSONDecodeError:
            logger.error(f"Error decoding JSON response - '{url}'")
            return None

        return data

    def downloadFile(self, url, destination, overwrite=False, params=None, proxies=dict()):
        """
        Download a file from the InvenTree server.

        Args:
            destination: Filename (string)

        - If the "destination" is a directory, use the filename of the remote URL
        """

        if url.startswith('/'):
            url = url[1:]

        fullurl = urljoin(self.base_url, url)

        if os.path.exists(destination) and os.path.isdir(destination):

            destination = os.path.join(
                destination,
                os.path.basename(fullurl)
            )

        destination = os.path.abspath(destination)

        if os.path.exists(destination) and not overwrite:
            raise FileExistsError(f"Destination file '{destination}' already exists")

        auth_options = self._getAuthOptions()
        headers = auth_options['headers']

        with requests.get(
            fullurl,
            stream=True,
            auth=auth_options['auth'],
            cookies=auth_options['cookies'],
            headers=headers,
            params=params,
            timeout=self.timeout,
            proxies=self.proxies,
            verify=self.strict,
        ) as response:

            # Error code
            if response.status_code >= 300:
                detail = {
                    'detail': 'Error occurred during file download',
                    'url': url,
                    'status_code': response.status_code,
                    'body': response.text
                }

                if headers:
                    detail['headers'] = headers

                raise requests.exceptions.HTTPError(detail)

            headers = response.headers

            if not url.startswith('media/report') and not url.startswith('media/label') and 'Content-Type' in headers and 'text/html' in headers['Content-Type']:
                logger.error(f"Error downloading file '{url}': Server return invalid response (text/html)")
                return False

            with open(destination, 'wb') as f:

                for chunk in response.iter_content(chunk_size=16 * 1024):
                    f.write(chunk)

        logger.info(f"Downloaded '{url}' to '{destination}'")
        return True

    def scanBarcode(self, barcode_data):
        """Scan a barcode to see if it matches a known object"""

        if type(barcode_data) is dict:
            barcode_data = json.dumps(barcode_data)

        response = self.post(
            'barcode/',
            {
                'barcode': str(barcode_data),
            }
        )

        return response
