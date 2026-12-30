"""
Republish every Assistant's kind-10002 relay list.

Optional. An Assistant that already has a profile is not sent its list again
after a setting changes it (`ASSISTANT_OUTBOX_ON_TA_RELAY`, `TRUSTED_LIST_RELAY`).
Run this if the Observer service, which reads an Assistant's AI keys from the
relays the list names, too often finds too few of them answering.

Dry by default: prints the list that would be sent and how many Assistants.

Usage (from a brainstorm-server pod):
    poetry run python -m scripts.republish_assistant_relay_lists
    poetry run python -m scripts.republish_assistant_relay_lists --apply
    poetry run python -m scripts.republish_assistant_relay_lists --apply --observer <hex>
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.database import db_session  # noqa: E402
from app.repos.brainstorm_nsec import (  # noqa: E402
    select_observer_nsecs_on_db,
    select_observer_signers_on_db,
)
from app.services.assistant_profile_service import (  # noqa: E402
    assistant_relay_list,
    republish_assistant_relay_list,
)
from app.utils.encryption import load_keys_from_file  # noqa: E402

AT_ONCE = 5


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Send the lists.")
    parser.add_argument("--observer", help="Only this Observer (hex pubkey).")
    args = parser.parse_args()
    load_keys_from_file()

    async with db_session() as db:
        observers = [
            pk for pk, _ in await select_observer_signers_on_db(db, args.observer)
        ]
        nsecs = await select_observer_nsecs_on_db(db, observers)

    print(f"relay list: {assistant_relay_list()}")
    print(f"assistants: {len(nsecs)} of {len(observers)} observers")
    if not args.apply:
        print("dry run: pass --apply to send")
        return 0

    gate = asyncio.Semaphore(AT_ONCE)
    failed: list[str] = []

    async def republish_one(observer: str, nsec: str) -> None:
        async with gate:
            try:
                sent = await republish_assistant_relay_list(nsec)
            except Exception as e:  # noqa: BLE001
                print(f"{observer}\tfailed\t{e!r}")
                sent = False
            if not sent:
                failed.append(observer)

    await asyncio.gather(*(republish_one(observer, nsec) for observer, nsec in nsecs))
    print(f"sent: {len(nsecs) - len(failed)}, failed: {len(failed)}")
    for observer in failed:
        print(f"failed\t{observer}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
