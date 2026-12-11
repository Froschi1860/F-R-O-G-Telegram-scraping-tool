import telethon
import traceback
from frog.backend.core.interface_classes.ErrorLog import write_error_log

# Message retrieval moved to frog.collection.collector (Baustein 1): messages
# are now normalised and stored (original identifiers, UTC) by the collector.


async def channel_exists(client: telethon.TelegramClient, channel_id: int) -> bool:
    channel_exists = True
    try:
        peer = await client.get_input_entity(channel_id)
        if not type(peer) == telethon.types.InputPeerChannel:
            write_error_log("NotAChannel", f"Peer {channel_id} is not channel")
            raise ValueError
    except ValueError:
        channel_exists = False
        write_error_log(
            "Channel does not exist", f"Channel with id {channel_id} does not exist"
        )
    except telethon.errors.UsernameInvalidError:
        channel_exists = False
        write_error_log(
            "UsernameInvalidError",
            f"Invalid username entered. Reference/ID = {channel_id}",
        )
    except Exception:
        channel_exists = False
        write_error_log("Unknown", traceback.format_exc())
    return channel_exists
