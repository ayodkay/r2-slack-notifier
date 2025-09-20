import os
import json
import signal
import threading
import boto3
from dotenv import load_dotenv
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

load_dotenv()

# --- Configuration ---
CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID")
CLOUDFLARE_R2_BUCKET_NAME = os.getenv("CLOUDFLARE_R2_BUCKET_NAME")
CLOUDFLARE_R2_ACCESS_KEY_ID = os.getenv("CLOUDFLARE_R2_ACCESS_KEY_ID")
CLOUDFLARE_R2_SECRET_ACCESS_KEY = os.getenv("CLOUDFLARE_R2_SECRET_ACCESS_KEY")
SLACK_BOT_TOKEN = os.getenv("SLACK_BOT_TOKEN")
SLACK_CHANNEL_ID = os.getenv("SLACK_CHANNEL_ID")
STATE_FILE = os.getenv("STATE_FILE", "state.json")
# Poll interval in seconds (default: 1 hour)
POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", 3600))

# --- Initialize Clients ---
s3_client = boto3.client(
    "s3",
    endpoint_url=f"https://{CLOUDFLARE_ACCOUNT_ID}.r2.cloudflarestorage.com",
    aws_access_key_id=CLOUDFLARE_R2_ACCESS_KEY_ID,
    aws_secret_access_key=CLOUDFLARE_R2_SECRET_ACCESS_KEY,
    region_name="auto",
)
slack_client = WebClient(token=SLACK_BOT_TOKEN)


def load_previous_state():
    """Loads the previous state of the R2 bucket from the state file."""
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r") as f:
            return json.load(f)
    return {}


def get_current_state():
    """Gets the current state of the R2 bucket."""
    current_state = {}
    try:
        paginator = s3_client.get_paginator("list_objects_v2")
        pages = paginator.paginate(Bucket=CLOUDFLARE_R2_BUCKET_NAME)
        for page in pages:
            for obj in page.get("Contents", []):
                current_state[obj["Key"]] = {
                    "etag": obj["ETag"],
                    "last_modified": obj["LastModified"].isoformat(),
                }
    except Exception as e:
        print(f"Error getting current state from R2: {e}")
    return current_state


def compare_states(previous_state, current_state):
    """Compares the previous and current states to find changes."""
    new_files = [f for f in current_state if f not in previous_state]
    deleted_files = [f for f in previous_state if f not in current_state]
    modified_files = [
        f
        for f in previous_state
        if f in current_state and previous_state[f]["etag"] != current_state[f]["etag"]
    ]
    return new_files, deleted_files, modified_files


def send_slack_notification(new_files, deleted_files, modified_files):
    """Sends a Slack notification with the detected changes."""
    if not any([new_files, deleted_files, modified_files]):
        print("No changes detected.")
        return

    message = f"Cloudflare R2 Bucket '{CLOUDFLARE_R2_BUCKET_NAME}' Change Report:\n"

    if new_files:
        message += f"\n*New Files:*\n" + "\n".join(f"- `{f}`" for f in new_files)

    if deleted_files:
        message += f"\n*Deleted Files:*\n" + "\n".join(f"- `{f}`" for f in deleted_files)

    if modified_files:
        message += f"\n*Modified Files:*\n" + "\n".join(f"- `{f}`" for f in modified_files)

    try:
        slack_client.chat_postMessage(channel=SLACK_CHANNEL_ID, text=message)
        print("Slack notification sent.")
    except SlackApiError as e:
        # SlackApiError.response may not always have 'error'
        err = getattr(e, "response", {}).get("error", str(e))
        print(f"Error sending Slack notification: {err}")


def save_current_state(current_state):
    """Saves the current state of the R2 bucket to the state file."""
    with open(STATE_FILE, "w") as f:
        json.dump(current_state, f, indent=4)


def main():
    """Main function to run the monitoring process once."""
    print("Starting R2 bucket monitoring...")
    previous_state = load_previous_state()
    current_state = get_current_state()
    new_files, deleted_files, modified_files = compare_states(
        previous_state, current_state
    )
    send_slack_notification(new_files, deleted_files, modified_files)
    save_current_state(current_state)
    print("R2 bucket monitoring finished.")


# --- Scheduler / Runner ---
_stop_event = threading.Event()


def _signal_handler(signum, frame):
    print(f"Received signal {signum}, stopping...")
    _stop_event.set()


# Register signal handlers for graceful shutdown
signal.signal(signal.SIGINT, _signal_handler)
signal.signal(signal.SIGTERM, _signal_handler)


def run_poll_loop(interval_seconds: int = POLL_INTERVAL_SECONDS):
    """Run the main() function immediately, then wait interval_seconds between runs.

    This uses an Event to allow graceful shutdown when SIGINT/SIGTERM are received.
    """
    print(f"Entering poll loop: running every {interval_seconds} seconds (Ctrl+C to stop)")
    while not _stop_event.is_set():
        try:
            main()
        except Exception as e:
            print(f"Unhandled error during monitoring run: {e}")

        # Wait for the interval or until stop event is set
        if _stop_event.wait(interval_seconds):
            break

    print("Exited poll loop. Goodbye.")


if __name__ == "__main__":
    run_poll_loop()
