# House Hunter no Windows

[English](windows.md)

Para quem recebeu o arquivo `House-Hunter-Setup.exe`. Não é preciso instalar mais
nada nem ter conta. Funciona no Windows 10 e 11 de 64 bits.

## Instalar

1. Dê dois cliques em `House-Hunter-Setup.exe`.
2. O Windows pode mostrar **"O Windows protegeu o computador"**, porque o programa não
   tem uma assinatura digital paga. Continue só se você recebeu o arquivo de alguém em
   quem confia: clique em **Mais informações** e depois em **Executar assim mesmo**.
3. Siga os passos. Não é pedida senha de administrador.

## Usar

Abra **House Hunter** pelo menu Iniciar. O programa abre na própria janela.

1. Escolha **Aluguel** ou **Compra** e a cidade, e clique em **Continuar**. Porto Alegre
   já vem pronta. Para outra, escolha **Outra cidade**, escreva o nome e a sigla do estado
   e clique em **Preparar cidade**; leva alguns minutos e usa a internet.
2. Preencha o que importa para você: preço, tamanho, bairros, lugares. Clique em **Criar e
   buscar nos sites**. A busca pode levar de alguns minutos a mais de uma hora, porque
   cada site é consultado devagar. Deixe o computador ligado.
3. Veja os imóveis na lista e no mapa. **Baixar arquivos** entrega a planilha e um mapa
   para quem quiser instalá-lo numa planilha do Google.

Em outro dia, **Buscar nos sites** atualiza a lista e diz quantos anúncios são novos.

Ao baixar, um aviso embaixo da janela diz onde o arquivo ficou, com os botões **Abrir** e
**Mostrar a pasta**. Os anúncios abrem no seu navegador de costume. Ctrl com + ou − aumenta ou
diminui tudo na janela, e Ctrl com 0 volta ao normal.

Para sair, feche a janela. O programa pergunta antes se houver uma busca em andamento ou
critérios não salvos.

## Seus dados

As suas buscas e os resultados ficam só neste computador, na pasta
`%LOCALAPPDATA%\House Hunter`. Quem enviou o programa não os vê. Para fazer uma cópia,
feche o programa e copie essa pasta.

O programa acessa os sites de imóveis, os dados públicos da cidade e do IBGE e o mapa do
OpenStreetMap. O programa funciona só neste computador, não em outro nem no celular.

## Atualizar e remover

- **Atualizar:** feche o programa e instale o arquivo novo por cima. As buscas ficam.
- **Remover:** Configurações → Aplicativos → House Hunter → Desinstalar. As buscas
  também ficam; para apagá-las, apague a pasta `%LOCALAPPDATA%\House Hunter`.

## Se algo der errado

- **A janela fica em branco ou para de responder:** feche o House Hunter e abra de novo.
- **Um site parou de trazer imóveis:** ele pode ter mudado ou recusado o acesso.
  Atualize o programa, se houver versão nova.
- **O programa não abre:** envie a quem lhe passou o programa a mensagem da janela e, se
  existir, o arquivo `house-hunter.log` da pasta acima. Leia-o antes: ele pode citar as
  suas buscas.

## Para quem distribui

O instalador é feito pelo GitHub Actions (`.github/workflows/windows.yml`) a partir do
código deste repositório, então não leva buscas de ninguém. A mesma rotina o instala
num Windows, abre, atualiza e remove antes de guardá-lo por 30 dias em **Actions →
windows → House-Hunter-Setup**. O arquivo vem dentro de um `.zip`: envie só o `.exe`.
