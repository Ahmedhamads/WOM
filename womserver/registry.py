"""Players currently connected, so an attack can be pushed to them live."""

ONLINE = {}

# The client opens a second connection for chat (chatServerUrl/chatServerPort in
# the bootstrap). That socket authenticates with chatAuthenticate, not with the
# game's authenticate, so it is tracked separately and never replaces the game
# session that city pushes go to.
CHAT_ONLINE = {}
