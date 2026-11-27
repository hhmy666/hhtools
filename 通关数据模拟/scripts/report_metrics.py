"""Report definitions transcribed from the supplied Redash SQL (2026-11-20).

Input rows represent DWS source rows within ONE level/parameter group.
One simulation currently supplies one entry for each virtual player, so it
cannot reproduce observed users' multi-entry/day histories or cohort filters.
"""

def _ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def aggregate_report_rows(rows):
    rows = list(rows)
    users = {(row['uid'], row.get('level_index')) for row in rows}
    duration = (sum(row['seconds'] for row in rows)
                if rows and all(row.get('seconds') is not None for row in rows) else None)
    successful_pressure = {(row.get('day', 0), row['uid'], row.get('level_index')) for row in rows
                           if row.get('wins', 0) > 0 and row.get('pressure', 0) > 0}
    successful_fuuu = {(row.get('day', 0), row['uid'], row.get('level_index')) for row in rows
                      if row.get('wins', 0) > 0 and row.get('pressure', 0) > 3}
    failed = [row for row in rows if row.get('wins', 0) == 0
              and row.get('dead_end') is not None and row['dead_end'] >= 0]
    failed_fuuu = {(row.get('day', 0), row['uid'], row.get('level_index'))
                   for row in failed if row['dead_end'] > 50}
    progress = _ratio(sum(row['dead_end'] for row in failed), len(failed))
    return {
        'mean_duration_seconds': _ratio(duration, len(users)) if duration is not None else None,
        'naked_win_rate': _ratio(sum(row.get('naked_wins', 0) for row in rows),
                                 sum(row.get('first_entries_no_unlimited', 0) for row in rows)),
        'failure_fuuu': _ratio(len(failed_fuuu), len(failed)),
        'failure_dead_end_progress_percent': progress,
        'failure_dead_end_progress': progress / 100 if progress is not None else None,
        'win_fuuu': _ratio(len(successful_fuuu), len(successful_pressure)),
        'high_pressure_count': _ratio(sum(row.get('pressure', 0) for row in rows if row.get('wins', 0) > 0),
                                      len(successful_pressure)),
        'failure_fuuu_samples': len(failed),
        'win_fuuu_samples': len(successful_pressure),
        'report_player_levels': len(users),
        'report_mean_cost': (_ratio(sum(row['cost'] for row in rows), len(users))
                             if rows and all(row.get('cost') is not None for row in rows) else None),
    }
