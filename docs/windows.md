# House Hunter on Windows

[Português](windows.pt-BR.md)

For someone who was given the file `House-Hunter-Setup.exe`. Nothing else has to be
installed and no account is needed. It runs on 64-bit Windows 10 and 11. The program
is in Portuguese.

## Install

1. Double-click `House-Hunter-Setup.exe`.
2. Windows may show **"Windows protected your PC"**, because the program has no paid
   digital signature. Go on only if the file came from someone you trust: click **More
   info**, then **Run anyway**.
3. Follow the steps. No administrator password is asked.

## Use

Open **House Hunter** from the Start menu. The program opens in a window of its own.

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
`%LOCALAPPDATA%\House Hunter`. Whoever sent you the program does not see them. To make
a copy, close the program and copy that folder.

The program reads the listing sites, the public data of the city and of IBGE, and
the map of OpenStreetMap. The program works on this computer only, not on another
one nor on a phone.

## Update and remove

- **Update:** close the program and install the new file over it. The searches stay.
- **Remove:** Settings → Apps → House Hunter → Uninstall. The searches stay here too; to
  erase them, delete the folder `%LOCALAPPDATA%\House Hunter`.

## If something goes wrong

- **The window stays blank or stops answering:** close House Hunter and open it again.
- **A site stopped bringing homes:** it may have changed or refused the access. Update
  the program, if there is a new version.
- **The program does not open:** send whoever gave it to you the message of the window
  and, if there is one, the file `house-hunter.log` of the folder above. Read it first: it
  may mention your searches.

## For whoever hands it out

The installer is made by GitHub Actions (`.github/workflows/windows.yml`) from the code
of this repository, so it carries nobody's searches. The same routine installs it on a
Windows computer, opens, updates and removes it before keeping it for 30 days in
**Actions → windows → House-Hunter-Setup**. The file comes inside a `.zip`: send only
the `.exe`.
