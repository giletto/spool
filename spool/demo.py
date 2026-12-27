"""Synthetic fixtures loaded only into a temporary demo database."""

import json
from datetime import UTC, datetime, timedelta

from .replay import Target
from .store import Store


def seed(store: Store, target: Target) -> None:
    reference = datetime.now(UTC)

    def ago(seconds: int) -> str:
        moment = reference - timedelta(seconds=seconds)
        return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    # Age, channel, event name, payload, previous response codes in chronological order.
    fixtures = [
        (3000, "deploys", "build.started", {"ref": "release/2.4", "build": 418}, []),
        (2610, "shipping", "parcel.created", {"parcel_id": "pc_8217", "items": 3}, [202]),
        (2160, "billing", "subscription.updated", {"plan": "studio", "seats": 6}, []),
        (1520, "deploys", "build.failed", {"build": 418, "stage": "unit-tests"}, [503]),
        (1030, "billing", "payment.refunded", {"currency": "USD", "amount": 3200}, [202]),
        (680, "shipping", "parcel.dispatched", {"parcel_id": "pc_8217", "zone": "west"}, []),
        (405, "deploys", "release.published", {"tag": "v2.4.0", "build": 419}, [202]),
        (210, "billing", "customer.created", {"customer_id": "cus_4561", "plan": "studio"}, []),
        (107, "shipping", "address.updated", {"order_id": "ord_0724", "zone": "north"}, [422]),
        (
            28,
            "billing",
            "invoice.paid",
            {
                "invoice_id": "inv_1042",
                "customer": {"id": "cus_4561", "plan": "studio"},
                "currency": "USD",
                "items": [
                    {"sku": "seat", "quantity": 6, "unit_amount": 1200},
                    {"sku": "storage", "quantity": 1, "unit_amount": 800},
                ],
                "amount_paid": 8000,
            },
            [503, 202],
        ),
    ]
    for index, (age, channel, name, data, codes) in enumerate(fixtures, 1):
        body = json.dumps(
            {
                "id": f"evt_{7200 + index}",
                "type": name,
                "created_at": ago(age),
                "data": data,
            },
            separators=(",", ":"),
        ).encode()
        headers = {
            "Host": f"127.0.0.1:{target.port}",
            "Content-Type": "application/json",
            "Content-Length": str(len(body)),
            "Accept": "application/json",
            "User-Agent": f"{channel.title()}-Demo/1.0",
            "X-Delivery-ID": f"del_{9800 + index}",
            "X-Event": name,
            "X-Request-ID": f"req_{2200 + index}",
            "X-Signature": "demo",
        }
        event_id = store.capture(channel, "POST", headers, body, received_at=ago(age))
        for position, code in enumerate(codes):
            response = {
                202: {"received": True, "bytes": len(body)},
                422: {"error": "Unknown delivery zone"},
                503: {"error": "Service unavailable"},
            }[code]
            store.record_attempt(
                event_id,
                target=str(target),
                created_at=ago(age - 4 - 12 * position),
                status=code,
                duration_ms=8 + index * 3 + position,
                response=json.dumps(response),
                error=None,
            )
