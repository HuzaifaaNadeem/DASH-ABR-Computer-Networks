"""Relay stdin/stdout to the origin from inside the client network namespace."""
import os
import select
import socket
import sys


def main():
    with socket.create_connection(('10.0.3.10', int(sys.argv[1])), timeout=10) as upstream:
        upstream.settimeout(None)
        readers = [sys.stdin.buffer, upstream]
        while upstream in readers:
            ready, _, _ = select.select(readers, [], [])
            for source in ready:
                if source is upstream:
                    data = upstream.recv(65536)
                    if not data:
                        return
                    sys.stdout.buffer.write(data)
                    sys.stdout.buffer.flush()
                else:
                    data = os.read(sys.stdin.fileno(), 65536)
                    if data:
                        upstream.sendall(data)
                    else:
                        readers.remove(source)
                        upstream.shutdown(socket.SHUT_WR)


if __name__ == '__main__':
    main()
