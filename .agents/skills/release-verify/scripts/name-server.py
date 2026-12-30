"""A name server that answers "no such name" until SIGUSR1, and from then on answers nothing.

    rv_run NAME -v "$RV_BIN:/rv:ro" --entrypoint python "$RV_IMAGE" -u /rv/name-server.py
    docker kill -s USR1 NAME

Give another container its address with --dns, on Docker's default bridge: on a user-defined
network Docker's own resolver stands in between.
Prints "dns up", "answered" per reply, "now silent" at the signal, then "query" per packet it
drops, so docker logs shows that something asked.
"""

import signal
import socket

silent = False


def go_silent(_signum: int, _frame: object) -> None:
    """Answer nothing from now on."""
    global silent
    silent = True
    print("now silent", flush=True)


def question_end(packet: bytes) -> int:
    """Return where the packet's one question ends: labels, a zero byte, type and class."""
    at = 12
    while packet[at]:
        at += packet[at] + 1
    return at + 5


def main() -> None:
    signal.signal(signal.SIGUSR1, go_silent)
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    # Other containers have to reach it, so it listens on every address of its own container.
    server.bind(("0.0.0.0", 53))  # noqa: S104
    print("dns up", flush=True)
    while True:
        packet, client = server.recvfrom(1500)
        if silent:
            print("query", flush=True)
            continue
        # Flags 0x8183: a response, recursion available, NXDOMAIN; one question, no records.
        header = packet[:2] + b"\x81\x83" + b"\x00\x01" + b"\x00" * 6
        server.sendto(header + packet[12 : question_end(packet)], client)
        print("answered", flush=True)


if __name__ == "__main__":
    main()
