"""Starts the supervisor of a run as a detached process and hands it the brief on stdin.

The supervisor leads its own session, so closing the caller's terminal or killing the caller's
process group does not touch it. It receives four environment variables of its own (the account
values and a fixed `PATH`) and the process id the starter adds, all configuration as arguments,
and the brief on standard input: argv and the environment can be read by other accounts, a pipe
cannot. The caller never waits for it; the process starter reaps it if it ends while the caller
still lives.
"""

from dataclasses import dataclass

from agents_dispatcher.application.errors import LaunchError, ProcessStartError
from agents_dispatcher.application.ports import ProcessSpec, ProcessStarter
from agents_dispatcher.domain.run import RunId


@dataclass(frozen=True)
class DetachedLauncherConfig:
    """Everything the launcher needs; none of it is secret."""

    interpreter: str
    bootstrap: str
    leading_args: tuple[str, ...]
    account_home: str
    account_user: str
    path: str
    store_path: str
    user_settings: str
    write_timeout_s: float


class DetachedSupervisorLauncher:
    """A `SupervisorLauncher` that starts `python -I <bootstrap> ...` in a new session."""

    def __init__(self, config: DetachedLauncherConfig, starter: ProcessStarter) -> None:
        """Keep the configuration and the starter; nothing is started until `launch`."""
        self._config = config
        self._starter = starter

    def launch(self, run_id: RunId, brief: str) -> None:
        """Start the supervisor and hand it the brief; raise `LaunchError` when that fails."""
        config = self._config
        # Encoded before the child exists: a brief that cannot be encoded must not leave one behind.
        data = brief.encode("utf-8")
        argv = (
            config.interpreter,
            "-I",
            "-B",
            config.bootstrap,
            *config.leading_args,
            "--run-id",
            run_id.value,
            "--store-path",
            config.store_path,
            "--account-home",
            config.account_home,
            "--account-user",
            config.account_user,
            "--user-settings",
            config.user_settings,
        )
        environment = {
            "HOME": config.account_home,
            "USER": config.account_user,
            "LOGNAME": config.account_user,
            "PATH": config.path,
        }
        spec = ProcessSpec(
            component="supervisor",
            argv=argv,
            cwd="/",
            environment=environment,
            run_id=run_id.value,
        )
        try:
            process = self._starter.start_detached(spec)
        except ProcessStartError as error:
            message = f"cannot start the supervisor: {error}"
            raise LaunchError(message) from error
        try:
            process.hand_over(data, config.write_timeout_s)
        except ProcessStartError as error:
            message = f"cannot hand the brief to the supervisor: {error}"
            raise LaunchError(message) from error
