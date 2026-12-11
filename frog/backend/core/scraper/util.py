import threading
import asyncio
import traceback
import queue
import telethon
from telethon.errors import ChannelPrivateError
from frog.backend.core.db import project_pseudonymizer, sqlite_db
from frog.backend.core.paths import media_dir
from frog.backend.core.interface_classes.ErrorLog import (
    write_error_log,
    FLOOD_WAIT_ABORT_THRESHOLD,
)
from frog.backend.core.interface_classes.Credentials import (
    query_all_credentials,
    update_credentials_flood_wait,
)


from frog.backend.core.interface_classes.ClientHandler import (
    ClientHandler,
    start_client,
    disconnect_client,
)
from frog.backend.core.interface_classes.ScrapeHandler import ScrapeHandler
from frog.backend.core.scraper_util.mapper_util import map_ref_to_id
from frog.backend.core.interface_classes.Credentials import Credentials
from frog.app_paths import run_lock_path
from frog.collection.collector import CollectionConfig, collect_channel
from frog.run_lock import RunLock

# Shared with background runs: only one collection at a time per installation.
run_lock = RunLock(run_lock_path)
from frog.storage.runs import finish_run, start_run


def start_scraper_thread(
    scrape_handler: ScrapeHandler,
    client_handler: ClientHandler,
    credentials: Credentials,
) -> str:
    scraper_thread = threading.Thread(
        target=run_scraper_thread,
        args=[scrape_handler, client_handler, credentials],
    )
    scraper_thread.start()
    return scraper_thread.name


def run_scraper_thread(
    scrape_handler: ScrapeHandler,
    client_handler: ClientHandler,
    credentials: Credentials,
) -> None:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(
        scrape_multiple_channels(scrape_handler, client_handler, credentials)
    )
    loop.close()


def collection_config(scrape_handler: ScrapeHandler) -> CollectionConfig:
    """GUI settings -> collection config (media files go to AppData/media)."""
    return CollectionConfig.from_legacy_cfg(
        {**scrape_handler.cfg(), "media_dir": media_dir}
    )


def start_scrape_job(
    scrape_handler: ScrapeHandler, client_handler: ClientHandler, refs: list, mode: str
) -> tuple:
    """Start one scraper job (button or monitoring cycle). Returns (status, body)."""
    if not run_lock.acquire("FROG window"):
        return 409, {
            "message": "A background run started by the Windows Task Scheduler is "
            "collecting right now. Please try again in a few minutes."
        }
    try:
        scrape_handler.create_scraper_queue(refs)
    except ValueError:
        run_lock.release()
        return 409, {"message": "Scraper jobs already scheduled."}
    scrape_handler.reset_errors_on_scrape()
    scrape_handler.reset_job_aborted()
    ready_credentials = [
        cred
        for cred in query_all_credentials()
        if client_handler.is_ready_for_scraping(cred)
    ]
    # Provenance: one run per scraper job (configuration, seeds, accounts).
    run_id = start_run(
        sqlite_db,
        run_type="scrape",
        config={**collection_config(scrape_handler).to_json_dict(), "mode": mode},
        seeds=[str(ref) for ref in refs],
        accounts=[
            project_pseudonymizer.account(cred.phone()) for cred in ready_credentials
        ],
    )
    scrape_handler.progress.start(run_id, len(refs), mode)
    if len(ready_credentials) == 0:
        finish_run(sqlite_db, run_id, status="failed")
        scrape_handler.progress.finish("failed")
        scrape_handler.reset_queue()
        run_lock.release()
        return 404, {"message": "No scrapers available."}
    scrape_handler.set_run_id(run_id)
    threads = [
        start_scraper_thread(scrape_handler, client_handler, cred)
        for cred in ready_credentials
    ]
    return 201, {"threads": len(threads), "run_id": run_id}


def finish_run_if_last_worker(scrape_handler: ScrapeHandler, phone: str) -> None:
    """Mark this worker as done; the last active worker closes the provenance run."""
    scrape_handler.scraper_done(phone)
    if scrape_handler.any_active_scraper():
        return
    run_lock.release()  # the job is over for this installation
    run_id = scrape_handler.pop_run_id()
    if run_id is None:
        return
    if scrape_handler.job_aborted():
        status = "aborted"
    elif scrape_handler.errors_on_scrape() == 0:
        status = "completed"
    else:
        status = "completed_with_errors"
    finish_run(sqlite_db, run_id, status=status)
    scrape_handler.progress.finish(status)
    scrape_handler.notify_job_finished(aborted=status == "aborted")


## Create an intermediary function that maps ref to id and consumes queue to call scrape_single_channel
def _stop_worker(scrape_handler: ScrapeHandler, phone: str, aborted: bool) -> None:
    """End this account's worker. "Abort scraper" stops it completely; if no
    other account is still working, the remaining jobs are dropped as well."""
    if aborted:
        scrape_handler.set_job_aborted()
    finish_run_if_last_worker(scrape_handler, phone)
    if not scrape_handler.any_active_scraper():
        scrape_handler.reset_queue()


async def scrape_multiple_channels(
    scrape_handler: ScrapeHandler,
    client_handler: ClientHandler,
    credentials: Credentials,
) -> None:
    phone = credentials.as_dict()["phone"]
    scrape_handler.set_active_scraper(phone)
    while True:
        if scrape_handler.abort_scraper(phone):
            # Abort pressed between channels (e.g. while names were resolved).
            scrape_handler.reset_abort_scraper(phone)
            _stop_worker(scrape_handler, phone, aborted=True)
            return
        if client_handler.all_numbers_unable_to_scrape(query_all_credentials()):
            finish_run_if_last_worker(scrape_handler, phone)
            scrape_handler.reset_queue()
            return
        channel_id = 0
        try:
            client = await start_client(credentials.as_dict(), client_handler)
            if client == None:
                # v1.0 waited here with queue.join(); with no other worker the
                # queue is never emptied and the scraper hung forever ("running",
                # abort ignored). The reason is in the error log.
                write_error_log(
                    "ClientUnavailable",
                    f"Could not start the Telegram client for {phone} "
                    "(flood wait or session problem). Scraper stopped for this account.",
                )
                scrape_handler.set_error_on_scrape()
                _stop_worker(scrape_handler, phone, aborted=False)
                return
            ref = scrape_handler.scraper_queue().get(False)

            channel_id = await map_ref_to_id(client, ref)
            await disconnect_client(credentials.as_dict(), client, client_handler)

        except queue.Empty:
            await disconnect_client(credentials.as_dict(), client, client_handler)
            break
        if channel_id == -1:
            scrape_handler.progress.channel_started(phone, 0)
            scrape_handler.progress.channel_finished(phone, "not_found")
            if not scrape_handler.user_queue_reset():
                scrape_handler.scraper_queue().task_done()
            continue
        scrape_handler.set_cur_id(channel_id, phone)
        aborted = await scrape_single_channel(
            scrape_handler, client_handler, credentials
        )
        scrape_handler.set_last_scraped(channel_id, phone)
        if not scrape_handler.user_queue_reset():
            scrape_handler.scraper_queue().task_done()
        if aborted:
            _stop_worker(scrape_handler, phone, aborted=True)
            return

    finish_run_if_last_worker(scrape_handler, phone)
    scrape_handler.scraper_queue().join()
    scrape_handler.reset_queue()


async def scrape_single_channel(
    scrape_handler: ScrapeHandler,
    client_handler: ClientHandler,
    credentials: Credentials,
) -> bool:
    """Collect one channel. Returns True if the user aborted the scraper."""
    phone = credentials.as_dict()["phone"]
    channel_id = scrape_handler.cur_id(phone)
    config = collection_config(scrape_handler)
    run_id = scrape_handler.run_id()
    own_run = run_id is None
    if own_run:
        # Defensive: every collection is attributable to a provenance run.
        run_id = start_run(
            sqlite_db,
            run_type="scrape",
            config=config.to_json_dict(),
            seeds=[str(channel_id)],
            accounts=[project_pseudonymizer.account(phone)],
        )
    client = await start_client(credentials.as_dict(), client_handler)
    if client == None:
        if own_run:
            finish_run(sqlite_db, run_id, status="failed")
        return False
    failed = False
    aborted = False
    stats = None
    scrape_handler.progress.channel_started(phone, channel_id)
    try:
        result = await collect_channel(
            db=sqlite_db,
            client=client,
            channel_id=channel_id,
            run_id=run_id,
            account_key=project_pseudonymizer.account(phone),
            config=config,
            should_abort=lambda: scrape_handler.abort_scraper(phone),
            on_progress=lambda r: scrape_handler.progress.channel_update(
                phone, r.stats
            ),
        )
        stats = result.stats
        aborted = result.aborted
        if result.skipped:
            write_error_log(
                "MessageSkipped",
                f"{result.skipped} message(s) of channel {channel_id} could not be "
                "normalised and were skipped.",
            )
    except ChannelPrivateError:
        failed = True
        write_error_log(
            "ChannelPrivateError", f"The channel with id {channel_id} is private."
        )
        scrape_handler.set_error_on_scrape()
    except telethon.errors.FloodWaitError as e:
        failed = True
        scrape_handler.set_error_on_scrape()
        credentials.add_flood_wait(e.seconds)
        update_credentials_flood_wait(credentials)

        if e.seconds > FLOOD_WAIT_ABORT_THRESHOLD:
            write_error_log(
                "FloodWaitError",
                f"Flood wait error for {phone}. Wait is higher then threshold. Aborting scraper.",
            )
        else:
            write_error_log(
                "FloodWaitError",
                f"Flood wait error for {phone}. Waiting {e.seconds * 2} seconds to continue with next channel.",
            )
            await asyncio.sleep(e.seconds * 2)
    except Exception:
        failed = True
        write_error_log("Unknown", traceback.format_exc())
        scrape_handler.set_error_on_scrape()
    finally:
        # Abort requests are consumed here, whatever stage they hit.
        aborted = aborted or scrape_handler.abort_scraper(phone)
        scrape_handler.reset_abort_scraper(phone)
        outcome = "aborted" if aborted else "failed" if failed else "completed"
        scrape_handler.progress.channel_finished(phone, outcome, stats)
        if own_run:
            status = "completed_with_errors" if failed else "completed"
            finish_run(sqlite_db, run_id, status="aborted" if aborted else status)
    await disconnect_client(credentials.as_dict(), client, client_handler)
    return aborted
