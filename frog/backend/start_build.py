import sys


def main():
    # Started by the Windows Task Scheduler: one background collection cycle,
    # no window, no web server (see frog/background.py).
    if "--background-run" in sys.argv:
        from frog.background import main as background_main

        sys.exit(background_main())

    import webview
    from tendo import singleton
    from frog.backend import configure_json_encoder, reset_JSONEncoder_default

    me = singleton.SingleInstance()
    JSONEncoder_std_default = configure_json_encoder()
    webview.start()
    reset_JSONEncoder_default(JSONEncoder_std_default)


if __name__ == "__main__":
    main()
