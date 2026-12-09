import asyncio
import json
import os
import sys
import math
from typing import List, Dict, Optional
from colorama import init, Fore, Style

from pyrogram import Client, errors
from pyrogram.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ChatPermissions,
    ChatPrivileges
)
from pyrogram.raw import functions, types

# Força execução pura em modo texto (CLI) sem interface gráfica
os.environ["DISPLAY"] = ""
init(autoreset=True)

CONFIG_FILE = "config_cloner.json"
CHECKPOINT_FILE = "checkpoint_cloner.json"

BANNER = f"""{Fore.GREEN}{Style.BRIGHT}
       .---.
      /     \\
     | () () |     [ ANON TELEGRAM CLONER - CLI ONLY ]
      \\  ^  /      100% Terminal | Low Hardware Usage
       |||||       Anti-Ban & Anonymous Supergroup Builder
       '---'
{Style.RESET_ALL}"""


def clear_screen():
    os.system('cls' if os.name == 'nt' else 'clear')


def print_header():
    clear_screen()
    print(BANNER)
    print(f"{Fore.CYAN}{'='*60}{Style.RESET_ALL}\n")


class MultiBotPool:
    """Gerencia múltiplos bots em rodízio para evitar FloodWait e proteger a conta."""

    def __init__(self, api_id: int, api_hash: str, bot_tokens: List[str]):
        self.api_id = api_id
        self.api_hash = api_hash
        self.bot_tokens = bot_tokens
        self.clients: List[Client] = []
        self.cooldowns: Dict[int, float] = {}
        self.current_idx = 0

    async def start_all(self):
        print(f"{Fore.YELLOW}[*] Inicializando Pool de {len(self.bot_tokens)} Bots...{Style.RESET_ALL}")
        for idx, token in enumerate(self.bot_tokens):
            bot = Client(
                name=f"worker_bot_{idx}",
                api_id=self.api_id,
                api_hash=self.api_hash,
                bot_token=token,
                in_memory=True,
                no_updates=True
            )
            await bot.start()
            me = await bot.get_me()
            self.clients.append(bot)
            self.cooldowns[idx] = 0.0
            print(f"  {Fore.GREEN}✓ Bot #{idx+1} conectado: @{me.username}{Style.RESET_ALL}")

    async def stop_all(self):
        for bot in self.clients:
            try:
                await bot.stop()
            except Exception:
                pass

    async def get_available_bot(self) -> tuple[int, Client]:
        while True:
            now = asyncio.get_event_loop().time()
            for _ in range(len(self.clients)):
                idx = self.current_idx
                self.current_idx = (self.current_idx + 1) % len(self.clients)
                if now >= self.cooldowns[idx]:
                    return idx, self.clients[idx]
            min_wait = min(self.cooldowns.values()) - now
            sleep_time = max(1.0, min_wait)
            print(f"{Fore.YELLOW}[!] Bots em pausa preventiva. Aguardando {sleep_time:.1f}s...{Style.RESET_ALL}")
            await asyncio.sleep(sleep_time)

    def set_cooldown(self, idx: int, seconds: int):
        self.cooldowns[idx] = asyncio.get_event_loop().time() + seconds + 1


class TelegramAnonCloner:
    def __init__(self):
        self.config = self.load_config()
        self.checkpoint = self.load_checkpoint()
        self.user_client: Optional[Client] = None
        self.bot_pool: Optional[MultiBotPool] = None

    def load_config(self) -> dict:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        return {}

    def save_config(self):
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(self.config, f, indent=4, ensure_ascii=False)

    def load_checkpoint(self) -> dict:
        if os.path.exists(CHECKPOINT_FILE):
            with open(CHECKPOINT_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        return {"completed_sources": [], "topic_links": []}

    def save_checkpoint(self):
        with open(CHECKPOINT_FILE, "w", encoding="utf-8") as f:
            json.dump(self.checkpoint, f, indent=4, ensure_ascii=False)

    def setup_credentials(self):
        print_header()
        print(f"{Fore.WHITE}1. CONFIGURAÇÃO DE CREDENCIAIS E BOTS (MODO TERMINAL){Style.RESET_ALL}\n")
        if not self.config.get("api_id"):
            self.config["api_id"] = int(input("Digite seu API_ID: ").strip())
            self.config["api_hash"] = input("Digite seu API_HASH: ").strip()

        tokens = self.config.get("bot_tokens", [])
        print(f"Bots atualmente salvos: {Fore.CYAN}{len(tokens)}{Style.RESET_ALL}")
        add_more = input("Deseja adicionar tokens de bots agora? (s/n): ").strip().lower()
        if add_more == 's' or not tokens:
            print("Cole os tokens dos bots (um por linha). Digite 'FIM' para encerrar:")
            while True:
                t = input("> ").strip()
                if t.upper() == 'FIM':
                    break
                if ":" in t and t not in tokens:
                    tokens.append(t)
        self.config["bot_tokens"] = tokens
        self.save_config()

    async def connect_user(self):
        self.user_client = Client(
            "anon_master_session",
            api_id=self.config["api_id"],
            api_hash=self.config["api_hash"],
            no_updates=True
        )
        await self.user_client.start()

    async def list_and_select_sources(self) -> List[dict]:
        print_header()
        print(f"{Fore.YELLOW}[*] Carregando seus canais e grupos disponíveis...{Style.RESET_ALL}")
        dialogs = []
        async for dialog in self.user_client.get_dialogs():
            chat = dialog.chat
            if chat.type.name in ["CHANNEL", "SUPERGROUP", "GROUP"]:
                dialogs.append({
                    "id": chat.id,
                    "title": chat.title,
                    "type": chat.type.name
                })

        for idx, d in enumerate(dialogs):
            print(f"[{Fore.GREEN}{idx+1:02d}{Style.RESET_ALL}] {d['title']} ({Fore.CYAN}{d['type']}{Style.RESET_ALL})")

        print("\nDigite os números dos canais/grupos que deseja clonar separados por vírgula (ex: 1,3,5):")
        choices = input("> ").strip().split(",")
        selected = []
        for c in choices:
            if c.strip().isdigit():
                i = int(c.strip()) - 1
                if 0 <= i < len(dialogs):
                    selected.append(dialogs[i])
        return selected

    async def evaluate_bot_capacity(self, sources: List[dict]):
        print(f"\n{Fore.YELLOW}[*] Analisando volume total de mensagens para dimensionamento de Bots...{Style.RESET_ALL}")
        total_msgs = 0
        for src in sources:
            count = await self.user_client.get_chat_history_count(src["id"])
            src["msg_count"] = count
            total_msgs += count
            print(f"  - {src['title']}: ~{count} mensagens")

        num_bots = len(self.config["bot_tokens"])
        recommended_bots = max(1, math.ceil(total_msgs / 300))

        print(f"\n{Fore.CYAN}Total estimado: {total_msgs} mensagens | Bots ativos: {num_bots}{Style.RESET_ALL}")
        if num_bots < recommended_bots:
            print(f"{Fore.RED}[ALERTA DE CAPACIDADE]{Style.RESET_ALL} Para clonar {total_msgs} mensagens sem engasgos,")
            print(f"o recomendado são pelo menos {Fore.YELLOW}{recommended_bots} bots{Style.RESET_ALL}.")
            opt = input("Deseja adicionar mais tokens de bots agora? (s/n): ").strip().lower()
            if opt == 's':
                print("Cole os novos tokens (digite 'FIM' para continuar):")
                while True:
                    t = input("> ").strip()
                    if t.upper() == 'FIM':
                        break
                    if ":" in t and t not in self.config["bot_tokens"]:
                        self.config["bot_tokens"].append(t)
                self.save_config()

    def configure_workflow(self) -> dict:
        print_header()
        print(f"{Fore.WHITE}2. CONFIGURAÇÃO DE ESTRUTURA E PERSONALIZAÇÃO PRÉ-ENVIO{Style.RESET_ALL}\n")

        print("Escolha o modo de destino:")
        print(f"[{Fore.GREEN}1{Style.RESET_ALL}] Criar Novo Supergrupo Anônimo com Tópicos (Fórum)")
        print(f"[{Fore.GREEN}2{Style.RESET_ALL}] Criar Novo Supergrupo Anônimo sem Tópicos (Fluxo Único)")
        print(f"[{Fore.GREEN}3{Style.RESET_ALL}] Criar Comunidade (Canais associados independentes sem alterar título de grupo)")
        mode = input("Opção (1/2/3): ").strip()

        target_title = ""
        if mode in ["1", "2"]:
            target_title = input("\nNome do novo Supergrupo Anônimo: ").strip()

        print("\n--- Configuração de Botões & Links Finais ---")
        btn_start_text = input("Texto do botão 'Ir ao Início' (Enter para '⬆️ Ir ao Início'): ").strip() or "⬆️ Ir ao Início"
        btn_summary_text = input("Texto do botão 'Ir para Sumário' (Enter para '📑 Ir para o Sumário'): ").strip() or "📑 Ir para o Sumário"
        thumb_code_prefix = input("Código identificador na Thumb final (ex: #MODULO ou REF-): ").strip() or "ID:"
        thumb_path = input("Caminho local da imagem de Thumb Final (ou Enter para pular): ").strip()

        print("\n--- Configuração de Capas por Canal/Tópico ---")
        cover_mode = input("Adicionar capa nos canais clonados? [1] Antes | [2] Depois | [0] Não: ").strip()
        cover_path = ""
        cover_caption = ""
        if cover_mode in ["1", "2"]:
            cover_path = input("Caminho local da imagem/vídeo de capa: ").strip()
            cover_caption = input("Legenda formatada da capa (suporta HTML <b>, <i>, <tg-spoiler>): ").strip()

        summary_title = input("\nNome do Tópico Sumário (Enter para '📌 SUMÁRIO GERAL'): ").strip() or "📌 SUMÁRIO GERAL"
        summary_header = input("Texto de cabeçalho do Sumário (suporta HTML): ").strip() or "<b>📚 ÍNDICE DE CONTEÚDOS CLONADOS</b>\n\nSelecione abaixo para navegar:"

        return {
            "mode": mode,
            "target_title": target_title,
            "btn_start_text": btn_start_text,
            "btn_summary_text": btn_summary_text,
            "thumb_code_prefix": thumb_code_prefix,
            "thumb_path": thumb_path if os.path.exists(thumb_path) else None,
            "cover_mode": cover_mode,
            "cover_path": cover_path if os.path.exists(cover_path) else None,
            "cover_caption": cover_caption,
            "summary_title": summary_title,
            "summary_header": summary_header
        }

    async def create_anonymous_supergroup(self, title: str, enable_topics: bool) -> int:
        print(f"{Fore.YELLOW}[*] Criando Supergrupo Anônimo '{title}'...{Style.RESET_ALL}")
        chat = await self.user_client.create_supergroup(title=title, description="")
        chat_id = chat.id

        if enable_topics:
            peer = await self.user_client.resolve_peer(chat_id)
            await self.user_client.invoke(
                functions.channels.ToggleForum(channel=peer, enabled=True)
            )

        try:
            peer = await self.user_client.resolve_peer(chat_id)
            await self.user_client.invoke(
                functions.channels.ToggleParticipantsHidden(channel=peer, enabled=True)
            )
        except Exception:
            pass

        me = await self.user_client.get_me()
        await self.user_client.promote_chat_member(
            chat_id=chat_id,
            user_id=me.id,
            privileges=ChatPrivileges(
                can_manage_chat=True,
                can_delete_messages=True,
                can_manage_video_chats=True,
                can_restrict_members=True,
                can_promote_members=True,
                can_change_info=True,
                can_invite_users=True,
                can_pin_messages=True,
                can_manage_topics=True,
                is_anonymous=True
            )
        )

        await self.user_client.set_chat_permissions(
            chat_id=chat_id,
            permissions=ChatPermissions(can_send_messages=False)
        )

        for bot in self.bot_pool.clients:
            bot_me = await bot.get_me()
            await self.user_client.add_chat_members(chat_id, bot_me.id)
            await self.user_client.promote_chat_member(
                chat_id=chat_id,
                user_id=bot_me.id,
                privileges=ChatPrivileges(
                    can_post_messages=True,
                    can_edit_messages=True,
                    can_delete_messages=True,
                    can_pin_messages=True,
                    can_manage_topics=True
                )
            )
        print(f"{Fore.GREEN}✓ Supergrupo criado com sucesso e Bots configurados!{Style.RESET_ALL}")
        return chat_id

    async def create_forum_topic(self, chat_id: int, title: str) -> int:
        peer = await self.user_client.resolve_peer(chat_id)
        result = await self.user_client.invoke(
            functions.channels.CreateForumTopic(
                channel=peer,
                title=title[:128],
                random_id=self.user_client.rnd_id()
            )
        )
        for update in result.updates:
            if isinstance(update, types.UpdateNewChannelMessage):
                return update.message.id
        return 1

    def build_deep_link(self, chat_id: int, msg_id: int, thread_id: Optional[int] = None) -> str:
        clean_id = str(chat_id).replace("-100", "")
        if thread_id and thread_id > 1:
            return f"https://t.me/c/{clean_id}/{thread_id}/{msg_id}"
        return f"https://t.me/c/{clean_id}/{msg_id}"

    async def send_with_bot_pool(self, func_name: str, **kwargs):
        while True:
            idx, bot = await self.bot_pool.get_available_bot()
            try:
                method = getattr(bot, func_name)
                return await method(**kwargs)
            except errors.FloodWait as e:
                print(f"{Fore.YELLOW}[FloodWait] Bot #{idx+1} pausado por {e.value}s. Alternando bot...{Style.RESET_ALL}")
                self.bot_pool.set_cooldown(idx, e.value)
            except Exception as e:
                print(f"{Fore.RED}[Erro Bot #{idx+1}] {e} - Tentando novamente...{Style.RESET_ALL}")
                await asyncio.sleep(2)

    async def clone_single_source(self, source: dict, target_chat_id: int, wf: dict, summary_link_placeholder: str, index_num: int):
        src_id = source["id"]
        src_title = source["title"]

        if src_id in self.checkpoint["completed_sources"]:
            print(f"{Fore.CYAN}[Pulando] '{src_title}' já foi clonado anteriormente.{Style.RESET_ALL}")
            return

        print(f"\n{Fore.GREEN}>>> Clonando: {src_title}{Style.RESET_ALL}")

        thread_id = None
        if wf["mode"] == "1":
            thread_id = await self.create_forum_topic(target_chat_id, src_title)

        first_msg_id = None

        if wf["cover_mode"] == "1" and wf["cover_path"]:
            sent = await self.send_with_bot_pool(
                "send_photo",
                chat_id=target_chat_id,
                photo=wf["cover_path"],
                caption=wf["cover_caption"],
                message_thread_id=thread_id
            )
            first_msg_id = sent.id

        msg_ids = []
        async for msg in self.user_client.get_chat_history(src_id):
            if not msg.service:
                msg_ids.append(msg.id)
        msg_ids.reverse()

        total = len(msg_ids)
        for i, m_id in enumerate(msg_ids, 1):
            try:
                msg = await self.user_client.get_messages(src_id, m_id)
                if not msg or msg.empty:
                    continue

                sent_msg = None
                if msg.text:
                    sent_msg = await self.send_with_bot_pool(
                        "send_message",
                        chat_id=target_chat_id,
                        text=msg.text,
                        entities=msg.entities,
                        disable_web_page_preview=True,
                        message_thread_id=thread_id
                    )
                elif msg.media:
                    file_bytes = await self.user_client.download_media(msg, in_memory=True)
                    caption = msg.caption or ""
                    cap_entities = msg.caption_entities

                    if msg.photo:
                        sent_msg = await self.send_with_bot_pool(
                            "send_photo",
                            chat_id=target_chat_id,
                            photo=file_bytes,
                            caption=caption,
                            caption_entities=cap_entities,
                            message_thread_id=thread_id
                        )
                    elif msg.video:
                        sent_msg = await self.send_with_bot_pool(
                            "send_video",
                            chat_id=target_chat_id,
                            video=file_bytes,
                            caption=caption,
                            caption_entities=cap_entities,
                            message_thread_id=thread_id
                        )
                    elif msg.document:
                        sent_msg = await self.send_with_bot_pool(
                            "send_document",
                            chat_id=target_chat_id,
                            document=file_bytes,
                            caption=caption,
                            caption_entities=cap_entities,
                            message_thread_id=thread_id
                        )
                    elif msg.audio:
                        sent_msg = await self.send_with_bot_pool(
                            "send_audio",
                            chat_id=target_chat_id,
                            audio=file_bytes,
                            caption=caption,
                            caption_entities=cap_entities,
                            message_thread_id=thread_id
                        )

                if sent_msg and first_msg_id is None:
                    first_msg_id = sent_msg.id

                sys.stdout.write(f"\r  Progresso: [{i}/{total}] mensagens enviadas...")
                sys.stdout.flush()

                await asyncio.sleep(max(0.2, 1.5 / len(self.bot_pool.clients)))

            except Exception as e:
                print(f"\n{Fore.RED}[!] Falha na msg {m_id}: {e}{Style.RESET_ALL}")

        print()

        if wf["cover_mode"] == "2" and wf["cover_path"]:
            await self.send_with_bot_pool(
                "send_photo",
                chat_id=target_chat_id,
                photo=wf["cover_path"],
                caption=wf["cover_caption"],
                message_thread_id=thread_id
            )

        start_link = self.build_deep_link(target_chat_id, first_msg_id or 1, thread_id)
        code_tag = f"{wf['thumb_code_prefix']}{index_num:03d}"

        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton(wf["btn_start_text"], url=start_link),
                InlineKeyboardButton(wf["btn_summary_text"], url=summary_link_placeholder)
            ]
        ])

        final_caption = f"<b>{src_title}</b>\nCódigo: <code>{code_tag}</code>"

        if wf["thumb_path"]:
            await self.send_with_bot_pool(
                "send_photo",
                chat_id=target_chat_id,
                photo=wf["thumb_path"],
                caption=final_caption,
                reply_markup=keyboard,
                message_thread_id=thread_id
            )
        else:
            await self.send_with_bot_pool(
                "send_message",
                chat_id=target_chat_id,
                text=final_caption,
                reply_markup=keyboard,
                message_thread_id=thread_id
            )

        self.checkpoint["completed_sources"].append(src_id)
        self.checkpoint["topic_links"].append({
            "title": src_title,
            "code": code_tag,
            "url": start_link
        })
        self.save_checkpoint()

    async def run(self):
        self.setup_credentials()
        await self.connect_user()

        sources = await self.list_and_select_sources()
        if not sources:
            print(f"{Fore.RED}Nenhum canal selecionado. Encerrando.{Style.RESET_ALL}")
            return

        await self.evaluate_bot_capacity(sources)
        wf = self.configure_workflow()

        self.bot_pool = MultiBotPool(
            api_id=self.config["api_id"],
            api_hash=self.config["api_hash"],
            bot_tokens=self.config["bot_tokens"]
        )
        await self.bot_pool.start_all()

        try:
            if wf["mode"] in ["1", "2"]:
                enable_topics = (wf["mode"] == "1")
                target_chat_id = await self.create_anonymous_supergroup(wf["target_title"], enable_topics)

                summary_thread_id = None
                if enable_topics:
                    summary_thread_id = await self.create_forum_topic(target_chat_id, wf["summary_title"])

                summary_placeholder_msg = await self.send_with_bot_pool(
                    "send_message",
                    chat_id=target_chat_id,
                    text="⏳ <i>Gerando sumário automático...</i>",
                    message_thread_id=summary_thread_id
                )
                summary_link = self.build_deep_link(target_chat_id, summary_placeholder_msg.id, summary_thread_id)

                for idx, src in enumerate(sources, 1):
                    await self.clone_single_source(src, target_chat_id, wf, summary_link, idx)

                summary_lines = [wf["summary_header"], ""]
                for item in self.checkpoint["topic_links"]:
                    summary_lines.append(f"• <b>[{item['code']}]</b> <a href='{item['url']}'>{item['title']}</a>")

                final_summary_text = "\n".join(summary_lines)
                await self.send_with_bot_pool(
                    "edit_message_text",
                    chat_id=target_chat_id,
                    message_id=summary_placeholder_msg.id,
                    text=final_summary_text,
                    disable_web_page_preview=True
                )

                await self.user_client.pin_chat_message(
                    chat_id=target_chat_id,
                    message_id=summary_placeholder_msg.id,
                    both_sides=True
                )
                print(f"\n{Fore.GREEN}{Style.BRIGHT}[SUCESSO] Clonagem concluída e Tópico Sumário fixado!{Style.RESET_ALL}")

            elif wf["mode"] == "3":
                print(f"\n{Fore.YELLOW}[*] Modo Comunidade: Criando canais associados independentes...{Style.RESET_ALL}")
                for idx, src in enumerate(sources, 1):
                    new_chan = await self.user_client.create_channel(title=src["title"], description="")
                    for bot in self.bot_pool.clients:
                        bot_me = await bot.get_me()
                        await self.user_client.add_chat_members(new_chan.id, bot_me.id)
                        await self.user_client.promote_chat_member(
                            chat_id=new_chan.id,
                            user_id=bot_me.id,
                            privileges=ChatPrivileges(can_post_messages=True, can_edit_messages=True)
                        )
                    chan_link = f"https://t.me/c/{str(new_chan.id).replace('-100', '')}/1"
                    await self.clone_single_source(src, new_chan.id, wf, chan_link, idx)

                print(f"\n{Fore.GREEN}{Style.BRIGHT}[SUCESSO] Todos os canais da comunidade foram criados e clonados!{Style.RESET_ALL}")

        finally:
            await self.bot_pool.stop_all()
            await self.user_client.stop()


if __name__ == "__main__":
    app = TelegramAnonCloner()
    asyncio.run(app.run())