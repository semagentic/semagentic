"""Bridge one Docker Desktop stdio connection to a server socket inside the VM."""

import os
import select
import socket
import sys


def main(name):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(40)
        peer.connect("/links/" + name + ".sock")
        while True:
            ready = select.select([peer, sys.stdin.buffer], [], [], 40)[0]
            if not ready:
                return
            if peer in ready:
                data = peer.recv(65536)
                if not data:
                    return
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
            if sys.stdin.buffer in ready:
                data = os.read(0, 65536)
                if not data:
                    return
                peer.sendall(data)


if __name__ == "__main__":
    main(sys.argv[1])
