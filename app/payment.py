# The HTTP client for the payment provider (MockPay). Only the worker uses
# it. It turns the provider's answers into three outcomes the worker can
# act on: a result, PaymentDeclined (final), or PaymentUnavailable (try
# again later). PaymentTimeout is the uncertain case: we asked, but no
# answer came in time, so the charge may or may not have happened.
import httpx


class PaymentDeclined(Exception):
    """The provider said no (card declined). Retrying will not help."""


class PaymentUnavailable(Exception):
    """The provider failed or could not be reached. Retrying may help."""


class PaymentTimeout(PaymentUnavailable):
    """No answer in time: we do not know whether the call took effect."""


class PaymentClient:
    def __init__(self, base_url, timeout_seconds=2.0):
        self.base_url = base_url
        self.timeout = timeout_seconds          # never wait longer than this

    def charge(self, key, amount, currency, request_id):
        """Charge once per key. Returns the provider's charge id."""
        response = self._send("charge", "POST", "/charges", request_id, key,
                              {"amount": amount, "currency": currency})
        if response.status_code == 402:
            raise PaymentDeclined(response.text)
        return self._ok(response)["id"]

    def find_charge(self, key, request_id):
        """After a timeout: did the charge with this key go through?
        Returns its id, or None if the provider never made it."""
        response = self._send("find_charge", "GET", f"/charges/{key}", request_id)
        if response.status_code == 404:
            return None
        return self._ok(response)["id"]

    def refund(self, key, charge_id, amount, currency, request_id):
        """Refund once per key. Returns the provider's refund id."""
        response = self._send("refund", "POST", "/refunds", request_id, key,
                              {"chargeId": charge_id, "amount": amount, "currency": currency})
        return self._ok(response)["id"]

    def extra_headers(self, call):
        """More headers for this call ("charge", "find_charge" or "refund").
        None in real use; the payment demo overrides it to force failures."""
        return {}

    def _send(self, call, method, path, request_id, key=None, body=None):
        headers = dict(self.extra_headers(call))
        if request_id:
            headers["X-Request-ID"] = request_id      # lets the provider's logs join ours
        if key:
            headers["Idempotency-Key"] = key
        try:
            return httpx.request(method, self.base_url + path, json=body,
                                 headers=headers, timeout=self.timeout)
        except httpx.TimeoutException as err:
            raise PaymentTimeout(f"no answer within {self.timeout} s") from err
        except httpx.TransportError as err:
            raise PaymentUnavailable(f"cannot reach the provider: {err}") from err

    @staticmethod
    def _ok(response):
        if response.status_code >= 300:
            raise PaymentUnavailable(f"provider answered {response.status_code}")
        return response.json()
