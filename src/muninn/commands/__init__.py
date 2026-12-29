"""One module per subcommand (or family of them). Each has `register(subparsers)`, which sets the
parser default `run` to a function taking the parsed arguments and returning the exit code."""
