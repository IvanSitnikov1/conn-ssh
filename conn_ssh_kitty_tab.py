"""Kitty no-UI kitten for selecting and activating a newly opened SSH tab."""

from kittens.tui.handler import result_handler


def main(args):
    pass


@result_handler(no_ui=True)
def handle_result(args, data, target_window_id, boss):
    _, token, title, *command = args
    target = boss.window_id_map[target_window_id]
    window_id = boss.call_remote_control(
        target, ("launch", "--type=tab", "--title", title, "--", *command)
    )
    boss.set_active_window(int(window_id), switch_os_window_if_needed=True, activation_token=token)
    return "opened"
