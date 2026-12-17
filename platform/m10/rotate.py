#!/usr/bin/env python3
"""Local receiver replacement, not Kubernetes Secret rotation."""
import http.client
import threading
from gateway import make_receiver


def main():
    def exercise(expected_key, attempts):
        receiver = make_receiver(("127.0.0.1", 0), expected_key)
        thread = threading.Thread(target=receiver.serve_forever, daemon=True)
        thread.start()
        try:
            for label, credential, expected in attempts:
                conn = http.client.HTTPConnection("127.0.0.1", receiver.server_port, timeout=5)
                conn.request("POST", "/v1/messages", "{}", {"x-api-key": credential})
                response = conn.getresponse()
                response.read()
                if response.status != expected:
                    raise RuntimeError("unexpected receiver response")
                print(f"{label}: {str(response.status == 200).lower()}")
                conn.close()
        finally:
            receiver.shutdown()
            receiver.server_close()
            thread.join()
    exercise("m10-synthetic-key", [("original credential accepted before rotation", "m10-synthetic-key", 200)])
    exercise("m10-synthetic-new", [("retired credential accepted", "m10-synthetic-key", 401),
                                   ("new credential accepted", "m10-synthetic-new", 200)])


if __name__ == "__main__":
    main()
