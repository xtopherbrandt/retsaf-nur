import typer

from runcoach_cli.commands import (
    buildups,
    course,
    episodes,
    goal,
    imports,
    ingest,
    init,
    loads,
    paces,
    profile,
    ready,
    response,
    resting_hr,
    sessions,
    state,
    status,
    sync,
    workout,
)

app = typer.Typer(no_args_is_help=True)
profile_app = typer.Typer(no_args_is_help=True, help="Show or set the athlete profile and HR anchors.")
history_app = typer.Typer(no_args_is_help=True, help="Add, list or remove dated HR settings.")
loads_app = typer.Typer(no_args_is_help=True, help="Recompute saved session loads.")


@app.callback()
def callback() -> None:
    """runcoach: a CLI for the runcoach training-adaptation API."""


app.command(name="init")(init.init)
app.command(name="status")(status.status)
app.command(name="state")(state.state)
app.command(name="paces")(paces.paces)  # AC-8
app.command(name="ingest")(ingest.ingest)
app.command(name="sessions")(sessions.sessions)
app.command(name="resting-hr")(resting_hr.resting_hr)
app.command(name="buildups")(buildups.buildups)
app.command(name="import")(imports.import_archive)
app.command(name="import-status")(imports.import_status)
app.command(name="ready")(ready.ready)  # AC-1 AC-13
profile_app.command(name="show")(profile.show)
profile_app.command(name="set")(profile.set_profile)
history_app.command(name="add")(profile.history_add)
history_app.command(name="list")(profile.history_list)
history_app.command(name="remove")(profile.history_remove)
profile_app.add_typer(history_app, name="history")
app.add_typer(profile_app, name="profile")
loads_app.command(name="recompute")(loads.recompute)
app.add_typer(loads_app, name="loads")
app.add_typer(sync.sync_app, name="sync")
app.add_typer(goal.goal_app, name="goal")
app.add_typer(course.course_app, name="course")
app.add_typer(episodes.episodes_app, name="episodes")
app.add_typer(response.response_app, name="response")
app.add_typer(workout.workout_app, name="workout")  # AC-5 AC-6 AC-10 AC-11


def main():
    app()


if __name__ == "__main__":
    main()
