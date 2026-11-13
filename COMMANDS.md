# Comandos e ações do bot

## Comando slash

### `/setup`

Publica o painel de abertura de tickets no canal em que o comando foi
executado. Disponível apenas para administradores. O bot responde com uma
confirmação privada (ephemeral).

### `/painel_tickets`

Comando legado com a mesma função de `/setup`, mantido para compatibilidade.
Também é restrito a administradores.

### `/ping`

Exibe a latência atual do bot em milissegundos. A resposta é privada.

## Ações disponíveis nos painéis

Estas ações são botões e menus do Discord, não comandos digitados:

### Painel de abertura

O menu oferece dois tipos de atendimento:

- **Denúncia** — abre um formulário para relatar um ocorrido.
- **Outro Motivo / Suporte** — abre um formulário para dúvidas ou outros
  problemas.

Após o envio do formulário, o bot cria um canal privado para o usuário e a
equipe configurada.

### Dentro do ticket

- **Assumir Ticket** — disponível para a equipe; identifica quem atenderá o
  ticket.
- **Fechar Ticket** — disponível para a equipe; encerra o canal após cinco
  segundos e envia ao usuário um convite opcional para avaliar o atendimento
  por mensagem direta.

Os controles dos tickets que ainda estiverem abertos são restaurados
automaticamente quando o bot reinicia.

### Avaliação do atendimento

- O usuário seleciona uma nota de **0 a 5 estrelas**.
- **Enviar (Identificado)** ou **Enviar (Anônimo)** abre um formulário opcional
  para comentário e envia a avaliação ao canal configurado.
- **Não quero avaliar** encerra a avaliação sem enviar uma nota.

## Comandos de prefixo

Os comandos abaixo podem ser usados em mensagens do servidor:

### `!setup`

Publica o painel de abertura de tickets no canal atual. Disponível apenas para
administradores.

### `!ping`

Exibe a latência atual do bot em milissegundos.

### `!ajuda`

Lista os comandos e as funções do bot. Também pode ser chamado por `!help`,
`!commands` ou `!comandos`.

Para que comandos com `!` funcionem, habilite **Message Content Intent** nas
configurações do bot no Discord Developer Portal. O bot já solicita essa
intenção no código.