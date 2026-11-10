"""Launch the clean-room worker: python apps/xrai-worker.py --help"""

from xraienhance.worker import main

if __name__ == "__main__":
    raise SystemExit(main())
