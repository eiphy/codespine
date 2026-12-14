from sdk.session import CoreSession


def main() -> str:
    sess = CoreSession(session_ref="s1", workspace="default")
    return sess.session_ref


if __name__ == "__main__":
    _ = main()
