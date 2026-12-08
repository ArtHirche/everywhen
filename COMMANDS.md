# Comandos e ações do bot

## Comando slash

### `/setup`

Abre a interface visual de configuração, disponível apenas para administradores.
Nela, o administrador pode editar os textos e a cor do painel, configurar
cargos e canais deste servidor, definir o limite de tickets simultâneos,
gerenciar opções e publicar/atualizar os painéis.

### `/painel_tickets`

Publica ou atualiza diretamente o painel já configurado no canal atual.
Disponível apenas para administradores.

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
- **Fechar Ticket** — disponível para a equipe; solicita um resumo obrigatório
  de pelo menos 50 caracteres e inicia uma contagem regressiva de **10 minutos**
  no chat com o formato nativo de tempo do Discord (`<t:...:R>` / `<t:...:T>`).
  Durante esses 10 minutos o ticket continua ativo; ao fim do prazo, o canal é
  arquivado automaticamente, preservando o histórico, e a avaliação por DM é enviada.
- **Reabrir Ticket** — disponível para a equipe tanto durante a contagem de
  10 minutos (cancelando o arquivamento automático) quanto em um canal já
  arquivado (restaurando o acesso do solicitante e movendo o canal de volta para
  a categoria ativa).

O ticket é registrado no banco e seus controles são restaurados após reinício.
Tickets abertos existentes no formato antigo também são importados
automaticamente na primeira inicialização após a atualização.

O canal de logs recebe eventos de abertura (solicitante e motivo), atribuição
(atendente), fechamento (solicitante, atendente, responsável pelo fechamento e
resumo) e reabertura. Se o canal de logs estiver temporariamente indisponível,
os eventos ficam pendentes no banco e são reenviados quando o bot recuperar o
acesso.

### Avaliação do atendimento

- O usuário seleciona uma nota de **0 a 5 estrelas**.
- **Enviar (Identificado)** ou **Enviar (Anônimo)** abre um formulário opcional
  para comentário e envia a avaliação ao canal configurado.
- **Não quero avaliar** encerra a avaliação sem enviar uma nota.

## Comandos de prefixo

Os comandos abaixo podem ser usados em mensagens do servidor:

### `!setup`

Abre a interface visual de configuração. Disponível apenas para
administradores.

Na interface, o administrador pode:

- editar o título, o texto de apresentação e a cor do embed do painel
  (hexadecimal, como `#5865F2`);
- configurar por servidor o cargo da equipe, as categorias de tickets novos e
  arquivados, o canal de logs e o canal de avaliações;
- navegar pelas páginas do menu para selecionar qualquer cargo disponível
  (cargos gerenciados e `@everyone` não podem ser selecionados);
- definir o limite de tickets simultâneos por usuário (padrão: 5);
- adicionar e editar opções (nome sem emoji, descrição e emoji selecionado em
  um menu);
- remover opções, com confirmação; pelo menos uma opção deve permanecer;
- publicar ou atualizar o painel no canal atual.

As configurações são salvas por servidor e os painéis publicados são
atualizados quando as opções, textos ou cor mudam. O Discord permite até 25
opções por menu. Ao publicar ou editar, a confirmação informa o canal e inclui
um link direto para a mensagem. Novas opções usam uma dica padrão no formulário
de abertura; o emoji é configurado separadamente para padronizar o nome visível
da opção.

### `!ping`

Exibe a latência atual do bot em milissegundos.

### `!ajuda`

Lista os comandos e as funções do bot. Também pode ser chamado por `!help`,
`!commands` ou `!comandos`.

Para que comandos com `!` funcionem, habilite **Message Content Intent** nas
configurações do bot no Discord Developer Portal. O bot já solicita essa
intenção no código.