/* ---------------------------------------------------------------------------
 * Autopsie.exe — lanceur natif Windows (compilé depuis Linux via zig cc).
 *
 * Ce que fait ce binaire, dans l'ordre, à chaque double-clic :
 *   1. S'il manque, installe le moteur : télécharge le "Python embeddable
 *      package" OFFICIEL de python.org (~11 Mo) via PowerShell et le dézippe
 *      dans .\python-embed\ — une seule fois, sans admin, sans PATH.
 *   2. Lance launcher.py avec ce moteur. launcher.py gère les mises à jour
 *      du cerveau (autopsie.py) puis démarre le mode coach.
 *   3. Transmet tels quels les arguments (ex. : Autopsie.exe --demo).
 *
 * Le code applicatif vit HORS de l'exe : les mises à jour ne recompilent
 * jamais rien. Messages console en ASCII volontairement (zéro souci
 * d'encodage) ; le français accentué vit côté Python.
 * ------------------------------------------------------------------------- */

#define UNICODE
#define _UNICODE
#include <windows.h>
#include <stdio.h>
#include <wchar.h>

static const wchar_t *PY_URL =
    L"https://www.python.org/ftp/python/3.12.8/python-3.12.8-embed-amd64.zip";

static int existe(const wchar_t *p)
{
    return GetFileAttributesW(p) != INVALID_FILE_ATTRIBUTES;
}

/* Lance une ligne de commande, attend la fin, renvoie 1 si le processus a
 * pu etre cree ; *code recoit son code de sortie. */
static int lancer(wchar_t *cmdline, DWORD *code)
{
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof(si));
    si.cb = sizeof(si);
    if (!CreateProcessW(NULL, cmdline, NULL, NULL, TRUE, 0, NULL, NULL,
                        &si, &pi))
        return 0;
    WaitForSingleObject(pi.hProcess, INFINITE);
    GetExitCodeProcess(pi.hProcess, code);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return 1;
}

static void pause_fin(void)
{
    printf("\nAppuie sur Entree pour fermer...\n");
    getchar();
}

int wmain(int argc, wchar_t **argv)
{
    SetConsoleOutputCP(CP_UTF8);        /* la sortie de Python est en UTF-8 */
    SetConsoleTitleW(L"Autopsie");

    /* Dossier de l'exe ------------------------------------------------- */
    wchar_t dir[MAX_PATH];
    GetModuleFileNameW(NULL, dir, MAX_PATH);
    wchar_t *slash = wcsrchr(dir, L'\\');
    if (slash) *slash = 0;

    wchar_t py[MAX_PATH], launcher[MAX_PATH];
    _snwprintf(py, MAX_PATH, L"%s\\python-embed\\python.exe", dir);
    _snwprintf(launcher, MAX_PATH, L"%s\\launcher.py", dir);
    py[MAX_PATH - 1] = launcher[MAX_PATH - 1] = 0;

    /* 1. Moteur Python embarque ----------------------------------------- */
    if (!existe(py)) {
        printf("Premier lancement : installation du moteur Python embarque"
               " (~11 Mo, officiel python.org)...\n");
        static wchar_t ps[4096];
        _snwprintf(ps, 4096,
            L"powershell -NoProfile -ExecutionPolicy Bypass -Command "
            L"\"$ProgressPreference='SilentlyContinue';"
            L" Invoke-WebRequest -Uri '%s' -OutFile '%s\\py-embed.zip';"
            L" Expand-Archive -Force '%s\\py-embed.zip' '%s\\python-embed';"
            L" Remove-Item '%s\\py-embed.zip'\"",
            PY_URL, dir, dir, dir, dir);
        ps[4095] = 0;
        DWORD code = 1;
        if (!lancer(ps, &code) || !existe(py)) {
            printf("\nEchec de l'installation du moteur.\n"
                   "Verifie ta connexion, ou installe-le a la main :\n"
                   "  1. telecharge python-3.12.8-embed-amd64.zip sur"
                   " python.org\n"
                   "  2. dezippe-le dans le dossier python-embed, a cote"
                   " de Autopsie.exe\n");
            pause_fin();
            return 1;
        }
        printf("Moteur installe. Il ne sera plus jamais retelecharge.\n\n");
    }

    /* 2. Le cerveau doit etre pilote par launcher.py --------------------- */
    if (!existe(launcher)) {
        printf("launcher.py est introuvable a cote de Autopsie.exe.\n"
               "Replace les fichiers du zip Autopsie dans ce dossier.\n");
        pause_fin();
        return 1;
    }

    /* 3. Construire :  "python.exe" "launcher.py" [args...] -------------- */
    static wchar_t cmd[8192];
    int n = _snwprintf(cmd, 8192, L"\"%s\" \"%s\"", py, launcher);
    for (int i = 1; i < argc && n > 0 && n < 8000; i++)
        n += _snwprintf(cmd + n, 8192 - n, L" \"%s\"", argv[i]);
    cmd[8191] = 0;

    DWORD code = 1;
    if (!lancer(cmd, &code)) {
        printf("Impossible de demarrer le moteur Python embarque.\n");
        pause_fin();
        return 1;
    }
    return (int)code;   /* launcher.py gere lui-meme ses pauses d'erreur */
}
