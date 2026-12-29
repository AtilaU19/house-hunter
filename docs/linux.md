# House Hunter on Linux

[Português](linux.pt-BR.md)

For someone who was given the file `House-Hunter-x86_64.AppImage`. It is a single file
that runs with nothing to install, on most 64-bit distributions from 2022 on: Ubuntu
22.04, Debian 12, Linux Mint 21, Fedora 36, openSUSE Tumbleweed, Arch and newer ones. The
program is in Portuguese.

## Open

1. Keep the file in a folder where it can stay, such as `Applications`. Go on only if it
   came from someone you trust.
2. Allow it to run: right-click it, open **Properties** and mark that it may be executed as
   a program. In a terminal, it is `chmod +x House-Hunter-x86_64.AppImage`.
3. Double-click it. The program opens in a window of its own, in a few seconds.
4. To open it from the menu next time, click **Pôr no menu de aplicativos** (add to the
   applications menu) in the question at the bottom of the window. If you answer no, the
   option stays in the right-click menu.

## Use

1. Choose **Aluguel** (rent) or **Compra** (purchase) and the city, and click
   **Continuar**. Porto Alegre comes ready. For another one, choose **Outra cidade**
   (another city), write its name and the letters of the state and click **Preparar
   cidade**; it takes a few minutes and uses the internet.
2. Fill in what matters to you: price, size, neighborhoods, places. Click **Criar e
   buscar nos sites** (create and search the sites). The search may take from a few
   minutes to more than an hour, because each site is read slowly. Keep the computer on.
3. See the homes in the list and on the map. **Baixar arquivos** (download files) gives
   the spreadsheet, and a map for who wants to install it in a Google spreadsheet.

On another day, **Buscar nos sites** updates the list and says how many listings are new.

After a download, a message at the bottom of the window says where the file is, with the
buttons **Abrir** (open) and **Mostrar a pasta** (show the folder). The listings open in
your usual browser. Ctrl with + or − makes everything in the window bigger or smaller,
and Ctrl with 0 goes back to normal.

To leave, close the window. The program asks first if a search is running or if there are
criteria not saved.

## Your data

Your searches and results stay on this computer only, in the folder
`~/.local/share/house-hunter`. Whoever sent you the program does not see them. To make a
copy, close the program and copy that folder.

The program reads the listing sites, the public data of the city and of IBGE, and the map
of OpenStreetMap. The program works on this computer only, not on another one nor on a
phone.

## Update and remove

- **Update:** close the program and open the new file once. The searches stay, and the menu
  opens the new one from then on. Then delete the old one.
- **Remove:** delete the file and, if you added it to the menu,
  `~/.local/share/applications/house-hunter.desktop` and
  `~/.local/share/icons/hicolor/256x256/apps/house-hunter.png`. The searches stay; to erase them,
  delete the folder `~/.local/share/house-hunter`.

## If something goes wrong

- **Nothing happens when opening:** check step 2. If the message in a terminal mentions
  FUSE, open it with `APPIMAGE_EXTRACT_AND_RUN=1 ./House-Hunter-x86_64.AppImage`.
- **The window stays blank or stops answering:** close House Hunter and open it again.
- **A site stopped bringing homes:** it may have changed or refused the access. Update
  the program, if there is a new version.
- **The program does not open:** send whoever gave it to you the message of the window
  and, if there is one, the file `house-hunter.log` of the folder above. Read it first: it
  may mention your searches.

## For whoever hands it out

The file is made by GitHub Actions (`.github/workflows/linux.yml`) from the code of this
repository, so it carries nobody's searches. The same routine opens its window on Ubuntu,
Debian, Fedora, openSUSE and Arch. It carries Qt, which is open source (LGPL); its license
is inside the file. It is kept for 30 days in **Actions → linux →
House-Hunter-x86_64.AppImage**, inside a `.zip`.
