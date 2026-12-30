"""Tests of the client of the TP-Link Easy Smart Switch."""

from collections.abc import Awaitable, Callable

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.tplink_easysmartswitch.const import TIMESTAMP
from custom_components.tplink_easysmartswitch.coordinator import create_switch
from custom_components.tplink_easysmartswitch.tplink import (
    EasySwitch,
    TpLinkSwitchCannotConnectError,
    TpLinkSwitchInvalidAuthError,
    TpLinkSwitchNotLoggedInError,
    TpLinkSwitchParseError,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

URL = "http://192.168.1.2"

SYSTEM_INFO = """<html><head><title>System Info</title></head><body>
<script type="text/javascript">
var info_ds = {
descriStr:[
"TL-SG108E"
],
macStr:[
"50:C7:BF:00:00:01"
],
firmwareStr:[
"1.0.0 Build 20171214 Rel.70905"
],
hardwareStr:[
"TL-SG108E 3.0"
]
};
</script>
</body></html>"""

# Port statistics of most models: the values are in a script of the body
PORT_STATISTICS = """<html><head><title>Port Statistics</title></head><body>
<script type="text/javascript">
var max_port_num = 2;
var all_info = {
state:[1,0,0,0],
link_status:[6,0,0,0],
pkts:[10,1,20,2,30,3,40,4,0,0]
};
</script>
</body></html>"""

# Port statistics of the models declaring the port number in the head
PORT_STATISTICS_HEAD = """<html><head><title>Port Statistics</title>
<script type="text/javascript">
var max_port_num = 2;
</script>
</head><body>
<script type="text/javascript">
var tmp_info = "1 6 10 1 20 2 ";
var tmp_info2 = "0 0 30 3 40 4 ";
</script>
</body></html>"""

# Answer of the switch when not logged in, and of logon.cgi
LOGIN_PAGE = """<html><head><title>Login</title>
<script type="text/javascript">
var logonInfo = new Array(
{code},
0,0);
</script>
</head><body><form action="logon.cgi" method="post"></form></body></html>"""

EXPECTED_PORTS = {
    1: {
        "state": "Enabled",
        "link_status": "1000M Full",
        "TxGoodPkt": "10",
        "TxBadPkt": "1",
        "RxGoodPkt": "20",
        "RxBadPkt": "2",
    },
    2: {
        "state": "Disabled",
        "link_status": "Link Down",
        "TxGoodPkt": "30",
        "TxBadPkt": "3",
        "RxGoodPkt": "40",
        "RxBadPkt": "4",
    },
}


@pytest.fixture
def switch(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> EasySwitch:
    """Return a client of the switch with a mocked session."""
    aioclient_mock.get(f"{URL}/", text=LOGIN_PAGE.format(code=0))
    return EasySwitch(
        "192.168.1.2", "admin", "secret", session=async_get_clientsession(hass)
    )


async def test_get_data_unsigned_counters(
    switch: EasySwitch, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the counters sent as negative signed integers are made unsigned."""
    aioclient_mock.get(
        f"{URL}/PortStatisticsRpm.htm",
        text=PORT_STATISTICS.replace("pkts:[10,", "pkts:[-1775203939,"),
    )
    data = await switch.get_data()
    assert data[1]["TxGoodPkt"] == "2519763357"


async def test_reboot(switch: EasySwitch, aioclient_mock: AiohttpClientMocker) -> None:
    """Test the reboot form is posted to the switch."""
    aioclient_mock.post(f"{URL}/reboot.cgi", text="<html></html>")
    await switch.reboot()
    assert aioclient_mock.mock_calls[0][2] == {
        "reboot_op": "reboot",
        "save_op": "false",
    }


@pytest.mark.parametrize("status", [200, 401])
async def test_reboot_not_logged_in(
    switch: EasySwitch, aioclient_mock: AiohttpClientMocker, status: int
) -> None:
    """Test the login page answered to the reboot is detected."""
    aioclient_mock.post(
        f"{URL}/reboot.cgi", status=status, text=LOGIN_PAGE.format(code=5)
    )
    with pytest.raises(TpLinkSwitchNotLoggedInError):
        await switch.reboot()


async def test_login(switch: EasySwitch, aioclient_mock: AiohttpClientMocker) -> None:
    """Test the credentials are posted to the switch, after getting its login page."""
    aioclient_mock.post(f"{URL}/logon.cgi")
    assert await switch.login()
    assert [(call[0], str(call[1])) for call in aioclient_mock.mock_calls] == [
        ("GET", f"{URL}/"),
        ("POST", f"{URL}/logon.cgi"),
    ]
    assert aioclient_mock.mock_calls[1][2] == {
        "username": "admin",
        "password": "secret",
        "cpassword": "",
        "logon": "Login",
    }


async def test_update_informations(
    switch: EasySwitch, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the MAC address and versions of the switch."""
    aioclient_mock.get(f"{URL}/SystemInfoRpm.htm", text=SYSTEM_INFO)
    await switch.update_informations()
    assert switch.host == "192.168.1.2"
    assert switch.mac_address == "50:C7:BF:00:00:01"
    assert switch.firmware_version == "1.0.0 Build 20171214 Rel.70905"
    assert switch.hardware_version == "TL-SG108E 3.0"


@pytest.mark.parametrize("page", [PORT_STATISTICS, PORT_STATISTICS_HEAD])
async def test_get_data(
    switch: EasySwitch, aioclient_mock: AiohttpClientMocker, page: str
) -> None:
    """Test the port statistics of both page layouts."""
    aioclient_mock.get(f"{URL}/PortStatisticsRpm.htm", text=page)
    data = await switch.get_data()
    assert data.pop(TIMESTAMP)
    assert data == EXPECTED_PORTS
    assert switch.port_number == 2


@pytest.mark.parametrize("status", [401, 404, 500])
async def test_login_page_status_ignored(
    switch: EasySwitch, aioclient_mock: AiohttpClientMocker, status: int
) -> None:
    """Test an HTTP error of the login page does not prevent the login."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/", status=status)
    aioclient_mock.post(f"{URL}/logon.cgi", text=LOGIN_PAGE.format(code=0))
    assert await switch.login()


@pytest.mark.parametrize("exception", [aiohttp.ClientError, TimeoutError])
async def test_login_page_connection_errors(
    switch: EasySwitch,
    aioclient_mock: AiohttpClientMocker,
    exception: type[Exception],
) -> None:
    """Test the connection errors and timeouts of the login page."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/", exc=exception())
    with pytest.raises(TpLinkSwitchCannotConnectError):
        await switch.login()


@pytest.mark.parametrize("code", [None, 0])
async def test_login_accepted(
    switch: EasySwitch, aioclient_mock: AiohttpClientMocker, code: int | None
) -> None:
    """Test a login answer without logonInfo or with the code 0 is a success."""
    text = "<html></html>" if code is None else LOGIN_PAGE.format(code=code)
    aioclient_mock.post(f"{URL}/logon.cgi", text=text)
    assert await switch.login()


async def test_login_wrong_credentials(
    switch: EasySwitch, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the logonInfo code of wrong credentials is an authentication error."""
    aioclient_mock.post(f"{URL}/logon.cgi", text=LOGIN_PAGE.format(code=1))
    with pytest.raises(TpLinkSwitchInvalidAuthError):
        await switch.login()


async def test_login_refused(
    switch: EasySwitch, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the other logonInfo codes are a refused login, not an auth error."""
    aioclient_mock.post(f"{URL}/logon.cgi", text=LOGIN_PAGE.format(code=3))
    assert not await switch.login()


@pytest.mark.parametrize("status", [200, 401, 403])
async def test_login_status_ignored(
    switch: EasySwitch, aioclient_mock: AiohttpClientMocker, status: int
) -> None:
    """Test the switch answering 401 to a successful login, as a real switch does."""
    aioclient_mock.post(
        f"{URL}/logon.cgi", status=status, text=LOGIN_PAGE.format(code=0)
    )
    assert await switch.login()


async def test_login_401_wrong_credentials(
    switch: EasySwitch, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the logonInfo code decides when the switch answers 401."""
    aioclient_mock.post(f"{URL}/logon.cgi", status=401, text=LOGIN_PAGE.format(code=1))
    with pytest.raises(TpLinkSwitchInvalidAuthError):
        await switch.login()


@pytest.mark.parametrize("status", [404, 500, 503])
async def test_login_http_errors(
    switch: EasySwitch, aioclient_mock: AiohttpClientMocker, status: int
) -> None:
    """Test the other HTTP errors of logon.cgi are connection errors."""
    aioclient_mock.post(f"{URL}/logon.cgi", status=status)
    with pytest.raises(TpLinkSwitchCannotConnectError):
        await switch.login()


@pytest.mark.parametrize(
    ("status", "exception"),
    [
        (401, TpLinkSwitchInvalidAuthError),
        (403, TpLinkSwitchInvalidAuthError),
        (404, TpLinkSwitchCannotConnectError),
        (500, TpLinkSwitchCannotConnectError),
        (503, TpLinkSwitchCannotConnectError),
    ],
)
async def test_page_http_errors(
    switch: EasySwitch,
    aioclient_mock: AiohttpClientMocker,
    status: int,
    exception: type[Exception],
) -> None:
    """Test only 401 and 403 without login page are authentication errors."""
    aioclient_mock.get(f"{URL}/PortStatisticsRpm.htm", status=status)
    with pytest.raises(exception):
        await switch.get_data()


@pytest.mark.parametrize(("status", "code"), [(200, 5), (401, 0), (401, 1)])
async def test_not_logged_in(
    switch: EasySwitch, aioclient_mock: AiohttpClientMocker, status: int, code: int
) -> None:
    """Test the login page is a lost session, not an authentication error.

    The TL-SG1024DE 3.0 answers it with a 401 status and the code of the last login.
    """
    page = LOGIN_PAGE.format(code=code)
    aioclient_mock.get(f"{URL}/SystemInfoRpm.htm", status=status, text=page)
    aioclient_mock.get(f"{URL}/PortStatisticsRpm.htm", status=status, text=page)
    with pytest.raises(TpLinkSwitchNotLoggedInError):
        await switch.update_informations()
    with pytest.raises(TpLinkSwitchNotLoggedInError):
        await switch.get_data()


@pytest.mark.parametrize(
    "page",
    [
        # No values
        "<script>var max_port_num = 2;</script>",
        # Unknown port state
        PORT_STATISTICS.replace("state:[1,0,0,0]", "state:[9,0,0,0]"),
        # Missing port values
        PORT_STATISTICS.replace("var max_port_num = 2;", "var max_port_num = 8;"),
    ],
)
async def test_get_data_unexpected_page(
    switch: EasySwitch, aioclient_mock: AiohttpClientMocker, page: str
) -> None:
    """Test an unexpected port statistics page is a parsing error."""
    aioclient_mock.get(f"{URL}/PortStatisticsRpm.htm", text=page)
    with pytest.raises(TpLinkSwitchParseError):
        await switch.get_data()


@pytest.mark.parametrize(
    "page",
    [
        # The values are not in the first script
        "<script>var a = 1;</script><script>macStr:[\n]</script>",
        # Empty MAC address
        '<script>var info_ds = {\nmacStr:[\n""\n]\n};</script>',
        # No value after the name
        "<script>var macStr</script>",
    ],
)
async def test_update_informations_unexpected_page(
    switch: EasySwitch, aioclient_mock: AiohttpClientMocker, page: str
) -> None:
    """Test the MAC address is required, and parsing errors."""
    aioclient_mock.get(f"{URL}/SystemInfoRpm.htm", text=page)
    with pytest.raises(TpLinkSwitchParseError):
        await switch.update_informations()
    assert switch.mac_address is None


@pytest.mark.parametrize("exception", [aiohttp.ClientError, TimeoutError])
async def test_connection_errors(
    switch: EasySwitch,
    aioclient_mock: AiohttpClientMocker,
    exception: type[Exception],
) -> None:
    """Test the connection errors and timeouts."""
    aioclient_mock.post(f"{URL}/logon.cgi", exc=exception())
    aioclient_mock.get(f"{URL}/SystemInfoRpm.htm", exc=exception())
    with pytest.raises(TpLinkSwitchCannotConnectError):
        await switch.login()
    with pytest.raises(TpLinkSwitchCannotConnectError):
        await switch.update_informations()


@pytest.mark.parametrize("cookie_from_login_page", [False, True])
@pytest.mark.usefixtures("socket_enabled")
async def test_session_cookie(
    hass: HomeAssistant, cookie_from_login_page: bool
) -> None:
    """Test the session cookie of the switch is kept although set by an IP address.

    The firmwares since 2023 answer the login page to the requests without the
    cookie set by logon.cgi, or by the login page on some models: logon.cgi then
    opens no session without it, although it answers a successful login.
    """
    cookie = "tplink_0123456789abcdef"
    logged_in = False

    def login_page(*, set_cookie: bool) -> web.Response:
        response = web.Response(text=LOGIN_PAGE.format(code=0))
        if set_cookie:
            response.set_cookie("H_P_SSID", cookie, max_age=600)
        return response

    async def root(request: web.Request) -> web.Response:
        return login_page(set_cookie=cookie_from_login_page)

    async def logon(request: web.Request) -> web.Response:
        nonlocal logged_in
        logged_in = (
            not cookie_from_login_page or request.cookies.get("H_P_SSID") == cookie
        )
        return login_page(set_cookie=not cookie_from_login_page)

    def page(text: str) -> Callable[[web.Request], Awaitable[web.Response]]:
        async def handler(request: web.Request) -> web.Response:
            if not logged_in or request.cookies.get("H_P_SSID") != cookie:
                return web.Response(text=LOGIN_PAGE.format(code=0))
            return web.Response(text=text)

        return handler

    app = web.Application()
    app.router.add_get("/", root)
    app.router.add_post("/logon.cgi", logon)
    app.router.add_get("/SystemInfoRpm.htm", page(SYSTEM_INFO))
    app.router.add_get("/PortStatisticsRpm.htm", page(PORT_STATISTICS))
    async with TestServer(app, host="127.0.0.1") as server:
        switch = create_switch(
            hass,
            {
                CONF_HOST: f"127.0.0.1:{server.port}",
                CONF_USERNAME: "admin",
                CONF_PASSWORD: "secret",
            },
        )
        assert await switch.login()
        await switch.update_informations()
        data = await switch.get_data()

    assert switch.mac_address == "50:C7:BF:00:00:01"
    data.pop(TIMESTAMP)
    assert data == EXPECTED_PORTS
