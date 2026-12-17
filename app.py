"""Entry point for the packaged ReadAloud.exe.

    ReadAloud.exe              start the background service (hotkeys + reading window)
    ReadAloud.exe --settings   open the settings window
"""
import sys

if __name__ == "__main__":
    if "--settings" in sys.argv[1:]:
        import readaloud_gui

        readaloud_gui.main()
    else:
        import readaloud

        readaloud.main()
