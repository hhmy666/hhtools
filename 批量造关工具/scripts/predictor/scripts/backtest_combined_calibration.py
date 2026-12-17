"""Refit first-attempt cost on new simulated traces, using template-family splits."""


from fit_tower_choices import _family


BLEND_OPTIONS = (0, .25, .5, .75, 1)


def normalized_family(template):
    name = _family(template)
    while name.startswith("fixed"):
        name = _family(name.removeprefix("fixed"))
    return name
