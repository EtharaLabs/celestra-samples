from functools import partial
from typing import TYPE_CHECKING

from sentry_sdk.integrations import DidNotEnable
from sentry_sdk.integrations.boto3._instrumentation import (
    _instrumented_api_call,
    _sentry_before_sign,
    _sentry_request_created,
)

if TYPE_CHECKING:
    from typing import Any

try:
    from botocore.client import BaseClient
except ImportError:
    raise DidNotEnable("botocore is not installed")


def _patch_botocore_client() -> None:
    orig_init = BaseClient.__init__

    def sentry_patched_init(self: "BaseClient", *args: "Any", **kwargs: "Any") -> None:
        orig_init(self, *args, **kwargs)
        meta = self.meta
        meta.events.register("request-created", _sentry_request_created)
        # run after other `before-sign` handlers, allowing it to see and preserve existing baggage.
        meta.events.register_last("before-sign", _sentry_before_sign)

    BaseClient.__init__ = sentry_patched_init  # type: ignore

    orig_make_api_call = BaseClient._make_api_call

    def sentry_patched_make_api_call(
        self: "BaseClient", operation_name: str, *args: "Any", **kwargs: "Any"
    ) -> "Any":
        return _instrumented_api_call(
            self.meta.service_model.service_id,
            operation_name,
            partial(orig_make_api_call, self, operation_name, *args, **kwargs),
        )

    BaseClient._make_api_call = sentry_patched_make_api_call  # type: ignore
