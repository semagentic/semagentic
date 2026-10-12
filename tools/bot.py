import os
import discord

# Ask Discord which events we want. message_content lets us read message text.
intents = discord.Intents.default()
intents.message_content = True

client = discord.Client(intents=intents)


@client.event
async def on_ready():
    print(f"Logged in as {client.user} - bot is online!")


@client.event
async def on_message(message):
    # Ignore our own messages so the bot doesn't talk to itself forever
    if message.author == client.user:
        return

    # Reply to "!hello" or to anyone who @mentions the bot
    if message.content.startswith("!hello") or client.user in message.mentions:
        where = f"#{message.channel}" if message.guild else "a DM"
        await message.reply(f"Hey {message.author.display_name}! 👋 I heard you in {where}.")


client.run("os.environ["DISCORD_TOKEN"]")