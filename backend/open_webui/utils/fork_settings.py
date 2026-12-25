"""Fork options live in the existing per-account UI settings, not server defaults."""


def fork_enabled(user, key: str) -> bool:
    ui = getattr(getattr(user, 'settings', None), 'ui', None) or {}
    options = ui.get('fork')
    return not isinstance(options, dict) or options.get(key) is not False
