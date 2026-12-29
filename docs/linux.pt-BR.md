# House Hunter no Linux

[English](linux.md)

Para quem recebeu o arquivo `House-Hunter-x86_64.AppImage`. É um arquivo só, que roda
sem instalar nada, na maioria das distribuições de 64 bits a partir de 2022: Ubuntu
22.04, Debian 12, Linux Mint 21, Fedora 36, openSUSE Tumbleweed, Arch e as mais novas.

## Abrir

1. Guarde o arquivo numa pasta em que ele possa ficar, como `Aplicativos`. Continue só se
   você o recebeu de alguém em quem confia.
2. Dê permissão para ele rodar: clique com o botão direito, abra **Propriedades** e marque
   que ele pode ser executado como um programa. No terminal, é
   `chmod +x House-Hunter-x86_64.AppImage`.
3. Dê dois cliques nele. Aparecem uma janela pequena e, no seu navegador, a página do
   programa.
4. Se quiser, clique em **Pôr no menu de aplicativos** para abri-lo pelo menu da próxima
   vez.

## Usar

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
`~/.local/share/house-hunter`. Quem enviou o programa não os vê. Para fazer uma cópia,
feche o programa e copie essa pasta.

O programa acessa os sites de imóveis, os dados públicos da cidade e do IBGE e o mapa do
OpenStreetMap. A página funciona só neste computador; o endereço dela não abre em outro
nem no celular.

## Atualizar e remover

- **Atualizar:** feche o programa e abra o arquivo novo uma vez. As buscas ficam, e o menu
  passa a abrir o novo. Depois, apague o antigo.
- **Remover:** apague o arquivo e, se o pôs no menu,
  `~/.local/share/applications/house-hunter.desktop` e
  `~/.local/share/icons/hicolor/256x256/apps/house-hunter.png`. As buscas ficam; para apagá-las,
  apague a pasta `~/.local/share/house-hunter`.

## Se algo der errado

- **Nada acontece ao abrir:** confira o passo 2. Se a mensagem no terminal falar em FUSE,
  abra com `APPIMAGE_EXTRACT_AND_RUN=1 ./House-Hunter-x86_64.AppImage`.
- **A página diz que o programa não está respondendo:** abra o House Hunter de novo.
- **Um site parou de trazer imóveis:** ele pode ter mudado ou recusado o acesso.
  Atualize o programa, se houver versão nova.
- **O programa não abre:** envie a quem lhe passou o programa a mensagem da janela e, se
  existir, o arquivo `house-hunter.log` da pasta acima. Leia-o antes: ele pode citar as
  suas buscas.

## Para quem distribui

O arquivo é feito pelo GitHub Actions (`.github/workflows/linux.yml`) a partir do código
deste repositório, então não leva buscas de ninguém. A mesma rotina abre a janela dele em
Ubuntu, Debian, Fedora, openSUSE e Arch. Ele fica guardado por 30 dias em **Actions → linux
→ House-Hunter-x86_64.AppImage**, dentro de um `.zip`.
