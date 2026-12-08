# Everywhen — bot de tickets para Discord

Bot para gerenciar tickets privados de atendimento, moderação e suporte em um
servidor Discord.

## Funcionalidades

- Abertura de tickets para denúncias e suporte geral.
- Interface administrativa para personalizar o painel e gerenciar suas opções.
- Canais privados com controles para a equipe assumir ou fechar tickets.
- Restauração dos controles de tickets abertos após reiniciar o bot.
- Avaliação opcional do atendimento, pública ou anônima.
- Comandos slash e comandos com prefixo `!`.
- Configurações administrativas persistidas localmente em SQLite por servidor.

Consulte [COMMANDS.md](COMMANDS.md) para a lista completa de comandos e ações.

## Requisitos

- Python 3.10 ou superior.
- Uma aplicação e um bot criados no [Discord Developer Portal](https://discord.com/developers/applications).
- Permissões do bot para ver canais, gerenciar canais, enviar mensagens, enviar embeds e ler o histórico de mensagens.

## Instalação

Clone o repositório e entre na pasta do projeto. Crie e ative um ambiente
virtual, depois instale as dependências:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Crie um arquivo `.env` na raiz do projeto:

```env
DISCORD_TOKEN=token_do_bot
STAFF_ROLE_ID=
AVALIACOES_CHANNEL_ID=
CATEGORIA_TICKETS_ID=
```

`TOKEN` também pode ser usado no lugar de `DISCORD_TOKEN` por compatibilidade.
Se ambos estiverem definidos, `DISCORD_TOKEN` tem prioridade. `STAFF_ROLE_ID`,
`AVALIACOES_CHANNEL_ID` e `CATEGORIA_TICKETS_ID` são valores legados opcionais:
na primeira inicialização, o bot os importa como valores iniciais para cada
servidor. Depois, configure e ajuste cargos e canais individualmente pela
interface `/setup`.

O arquivo `.env` está excluído do Git. Não adicione tokens ou outros segredos
ao repositório.

## Configuração do Discord

No Developer Portal, habilite as intenções privilegiadas **Server Members
Intent** e **Message Content Intent**. Convide o bot com os escopos `bot` e
`applications.commands`, concedendo as permissões descritas acima.

Depois de configurar o ambiente, inicie o bot:

```powershell
python bot.py
```

Use `/setup` ou `!setup` em um canal para abrir o editor visual. Nele, o
administrador pode alterar os textos e a cor do embed (em hexadecimal, como
`#5865F2`), adicionar/editar/remover opções, escolher o emoji de cada opção em
um menu e publicar ou atualizar o painel. Opções novas usam uma dica padrão no
formulário de abertura. `/painel_tickets` publica diretamente a configuração
atual. Em **Configurar servidor**, selecione o cargo de atendimento, categoria
dos tickets, canal de logs, categoria de arquivamento e canal de avaliações.
O menu de cargos é paginado para incluir todos os cargos disponíveis; cargos
gerenciados e `@everyone` não podem ser selecionados. Ao atualizar um painel, a
confirmação indica o canal e inclui um link direto para a mensagem editada.
Defina também o limite simultâneo por usuário (padrão: 5).

O canal de logs recebe abertura, atribuição, fechamento e reabertura. Para
fechar, o staff informa um resumo obrigatório de pelo menos 50 caracteres; o
ticket permanece ativo por **10 minutos** com um timer nativo do Discord no chat
(`<t:...:R>` / `<t:...:T>`) antes de ser arquivado automaticamente. O canal do
ticket é arquivado, não apagado: o histórico fica preservado e a equipe pode
reabri-lo tanto durante a contagem regressiva quanto depois de arquivado.

As configurações ficam no arquivo local `ticket_config.sqlite3`, que é ignorado
pelo Git. Inclua backups desse arquivo se precisar preservar as configurações
ao migrar o bot para outro ambiente.

## Testes

```powershell
python -m unittest discover -s tests -v
```

## Licença

Distribuído sob a licença [MIT](LICENSE). O aviso de copyright e o texto
completo estão no arquivo `LICENSE`.
