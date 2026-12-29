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

Abra **House Hunter** pelo menu Iniciar. Aparecem uma janela pequena e, no seu
navegador, a página do programa.

1. Escolha **Aluguel** ou **Compra** e a cidade, e clique em **Continuar**. Porto Alegre
   já vem pronta. Para outra, escolha **Outra cidade**, escreva o nome e a sigla do estado
   e clique em **Preparar cidade**; leva alguns minutos e usa a internet.
2. Preencha o que importa para você: preço, tamanho, bairros, lugares. Clique em **Criar e
   buscar nos sites**. A busca pode levar de alguns minutos a mais de uma hora, porque
   cada site é consultado devagar. Deixe o computador ligado.
3. Veja os imóveis na lista e no mapa. **Baixar arquivos** entrega a planilha e um mapa
   para quem quiser instalá-lo numa planilha do Google.

Em outro dia, **Buscar nos sites** atualiza a lista e diz quantos anúncios são novos.

Deixe a janela pequena aberta enquanto usa o programa. Se fechar a página sem querer,
clique em **Abrir a página**. Para sair, clique em **Fechar o House Hunter**.

## Seus dados

As suas buscas e os resultados ficam só neste computador, na pasta
`%LOCALAPPDATA%\House Hunter`. Quem enviou o programa não os vê. Para fazer uma cópia,
feche o programa e copie essa pasta.

O programa acessa os sites de imóveis, os dados públicos da cidade e do IBGE e o mapa do
OpenStreetMap. A página funciona só neste computador; o endereço dela não abre em
outro nem no celular.

## Atualizar e remover

- **Atualizar:** feche o programa e instale o arquivo novo por cima. As buscas ficam.
- **Remover:** Configurações → Aplicativos → House Hunter → Desinstalar. As buscas
  também ficam; para apagá-las, apague a pasta `%LOCALAPPDATA%\House Hunter`.

## Se algo der errado

- **A página diz que o programa não está respondendo:** abra o House Hunter de novo.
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
