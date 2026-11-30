"""Local chat-style customer interface backed by the shared application."""

import json
import shlex
from uuid import uuid4


HELP = {
    "/plans": "Show available memberships.",
    "/account NAME": "Add a customer.",
    "/buy CUSTOMER PLAN [KEY]": "Start a checkout.",
    "/pay ORDER [KEY]": "Record a synthetic payment event.",
    "/status CUSTOMER": "Show this customer's memberships.",
    "/renew SUBSCRIPTION [KEY]": "Queue a renewal.",
    "/help": "Show available commands.",
    "/quit": "Leave the session.",
}


def request_id(arguments, index):
    return arguments[index] if len(arguments) > index else str(uuid4())


def handle_command(operations, line):
    command, *args = shlex.split(line, posix=True) or ["/help"]
    match command, len(args):
        case "/help", 0:
            return HELP
        case "/plans", 0:
            return operations.list_plans()
        case "/account", 1:
            return operations.create_customer(args[0])
        case "/buy", 2 | 3:
            return operations.create_order(int(args[0]), int(args[1]), request_id(args, 2))
        case "/pay", 1 | 2:
            order = operations.get_order(int(args[0]))
            return operations.record_payment(
                order["id"], request_id(args, 1), order["amount_minor"], currency=order["currency"]
            )
        case "/status", 1:
            customer = int(args[0])
            return [item for item in operations.list_subscriptions() if item["customer_id"] == customer]
        case "/renew", 1 | 2:
            return operations.queue_renewal(int(args[0]), request_id(args, 1))
        case _:
            raise ValueError("Unknown command or argument count. Use /help.")


def run_chat(operations):
    print("MemberOps customer console | /help for commands | /quit to exit")
    while True:
        try:
            line = input("memberops> ")
            if line.strip() == "/quit":
                return
            print(json.dumps(handle_command(operations, line), indent=2, ensure_ascii=False))
        except (EOFError, KeyboardInterrupt):
            return
        except (KeyError, ValueError) as error:
            print(f"Could not complete the command: {error}")
