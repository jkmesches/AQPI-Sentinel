"""Find a radar that keeps sending pictures but shows no echo where it is raining.

`geometry` places a frame's pixels on 1 km cells around a radar, and `cells`
reduces a frame to two bitmaps over them. `views` holds what is known of each
radar's normal view and clutter, and `learn` makes it from past frames. `rule`
judges one set of frames, and `tracker` turns the readings into an alarm.
`frames` keeps the last frames of each radar in memory, for the checks in
`backend.checks.layer3_echo`.

Nothing here reads a file, a network or a clock, except `views.load_views`,
which reads the map file this package ships.
"""
