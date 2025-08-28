from aiogram import types
from aiogram.filters import Command
from models.bangumi import Bangumi

def register_commands(dp, handlers):
    dp.message.register(handlers.cmd_start, Command("start"))
    dp.message.register(handlers.cmd_add, Command("add"))
    dp.message.register(handlers.cmd_list, Command("list"))
    dp.message.register(handlers.cmd_remove, Command("remove"))
    dp.message.register(handlers.handle_remove_id, lambda m: m.text.isdigit())
    dp.message.register(handlers.receive_bangumi_id, Bangumi.waiting_for_bangumi_id)
    dp.message.register(handlers.receive_mikan_id, Bangumi.waiting_for_mikan_id)