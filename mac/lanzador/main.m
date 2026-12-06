// Tenca.app: el lanzador congelado de Tenca en macOS.
//
// Con firma ad-hoc, macOS ata los permisos de micrófono y de audio del sistema (TCC) al cdhash del bundle: un byte
// distinto en este binario, en el Info.plist o en el icono y el usuario tiene que volver a darlos. Por eso este
// programa no hace casi nada, se construye y se firma una sola vez (mac/construir_app.sh, en la CI) y no cambia al
// actualizar Tenca: lo que cambia es el Python que lanza (~/Library/Application Support/Tenca).
//
// TCC atribuye al proceso responsable (esta app, abierta por LaunchServices) lo que piden sus hijos. Por eso Python va
// como HIJO con posix_spawn y la app se queda esperando a que termine: no se sustituye por Python, no le cede la
// responsabilidad y no lo deja colgado de launchd (un proceso sin app responsable no recibe ni el aviso de permisos).
//
// Comportamiento (el contrato que comprueban tests/test_mac_app.py y mac/comprobar_app.py):
//   - falta SOPORTE/venv/bin/python3 o SOPORTE/arranque.py -> aviso «Tenca no está instalada del todo» y sale con 3;
//   - lanza [python3, arranque.py, argumentos sin los -psn_*] con TENCA_LANZADOR y TENCA_LANZADOR_PID en el entorno;
//   - SIGTERM, SIGINT, SIGHUP y SIGQUIT se reenvían al hijo; reabrir la app manda SIGUSR1 al hijo;
//   - Salir (Apple Event, cierre de sesión) -> SIGTERM al hijo, y SIGKILL a su grupo si a los 10 s sigue vivo;
//   - el hijo va en su propio grupo de procesos: al terminar él, lo que quede de su grupo (la grabadora, un
//     trabajo) recibe SIGTERM, para no dejar huérfano un proceso con el micro o el tap abiertos;
//   - sale con el código del hijo (128 + señal si murió por una señal); si el hijo sale con 3, el mismo aviso.
// Con TENCA_SIN_DIALOGO en el entorno los avisos van solo a stderr (tests y CI: nada de ventanas).

#import <Cocoa/Cocoa.h>

#include <errno.h>
#include <limits.h>
#include <pwd.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

// Sube solo si cambia el bundle (este fichero, mac/Info.plist o mac/Tenca.icns): para macOS cada versión del lanzador
// es otra app y vuelve a pedir los permisos. Es también CFBundleVersion y LANZADOR_VERSION de mac/instalar.sh.
#define LANZADOR_VERSION "1"

#ifndef FUENTE_SHA
#error "FUENTE_SHA (sha256 de main.m + Info.plist + Tenca.icns) lo pasa mac/construir_app.sh con -D"
#endif

// mac/comprobar_app.py busca esta cadena en el binario para saber de qué fuentes salió el zip commiteado.
__attribute__((used)) static const char kIdentificacion[] = "TencaLanzador " LANZADOR_VERSION " fuente " FUENTE_SHA;

static const int kSenalesReenviadas[] = {SIGTERM, SIGINT, SIGHUP, SIGQUIT};
#define N_SENALES (sizeof kSenalesReenviadas / sizeof kSenalesReenviadas[0])
static const int64_t kSegundosAntesDeMatar = 10;

static int gArgc;
static char **gArgv;
static pid_t gHijo = 0;         // 0: aún no hay hijo o ya terminó
static pid_t gGrupo = 0;        // grupo de procesos del hijo (su pid): el servidor y lo que lance
static BOOL gSaliendo = NO;     // applicationShouldTerminate: contestó NSTerminateLater
static int gCodigo = 0;         // código con el que sale el lanzador
// Los dispatch sources viven mientras el lanzador: referencias fuertes (con ARC, una variable local los soltaría).
static dispatch_source_t gSenales[N_SENALES];
static dispatch_source_t gVigia;

static BOOL SinDialogo(void) {
    const char *v = getenv("TENCA_SIN_DIALOGO");
    return v != NULL && v[0] != '\0' && strcmp(v, "0") != 0;
}

// Instalación a medias: siempre por stderr y, salvo TENCA_SIN_DIALOGO, en un aviso. Sale con 3 (como arranque.py).
static void __attribute__((noreturn)) InstalacionIncompleta(const char *detalle) {
    fprintf(stderr, "Tenca no está instalada del todo: %s. Vuelve a ejecutar el instalador.\n", detalle);
    if (!SinDialogo()) {
        // Una app agente no pasa sola al frente: sin esto el aviso quedaría detrás de otras ventanas.
        if (@available(macOS 14.0, *)) {
            [NSApp activate];
        } else {
            [NSApp activateIgnoringOtherApps:YES];
        }
        NSAlert *aviso = [[NSAlert alloc] init];
        aviso.messageText = @"Tenca no está instalada del todo";
        aviso.informativeText = @"Falta parte de la instalación. Vuelve a ejecutar el instalador de Tenca y ábrela "
                                @"otra vez.";
        [aviso addButtonWithTitle:@"Aceptar"];
        [aviso runModal];
    }
    exit(3);
}

static void HijoTerminado(int estado) {
    gHijo = 0;
    if (gGrupo > 0) kill(-gGrupo, SIGTERM);  // lo que quede del grupo (si no queda nada, ESRCH y ya está)
    gCodigo = WIFEXITED(estado) ? WEXITSTATUS(estado) : WIFSIGNALED(estado) ? 128 + WTERMSIG(estado) : 1;
    if (gSaliendo) {
        // Contesta al «Salir» pendiente: AppKit sigue con applicationWillTerminate:, que sale con gCodigo.
        [NSApp replyToApplicationShouldTerminate:YES];
    } else if (gCodigo == 3) {
        InstalacionIncompleta("arranque.py salió con 3 (detalle en ~/Library/Logs/Tenca/arranque.log)");
    }
    exit(gCodigo);
}

// Espera al hijo sin bloquear el bucle de eventos: aviso PROC_EXIT de dispatch y waitpid para recoger su estado.
static void VigilarHijo(void) {
    gVigia = dispatch_source_create(DISPATCH_SOURCE_TYPE_PROC, (uintptr_t)gHijo, DISPATCH_PROC_EXIT,
                                    dispatch_get_main_queue());
    dispatch_source_set_event_handler(gVigia, ^{
        int estado = 0;
        pid_t r;
        do {
            r = waitpid(gHijo, &estado, 0);
        } while (r < 0 && errno == EINTR);
        HijoTerminado(r == gHijo ? estado : 1 << 8);
    });
    dispatch_resume(gVigia);
    // Si el hijo terminó antes de crear el aviso, puede que este no llegue nunca: se mira una vez a mano. Todo corre
    // en la cola principal, así que el manejador no puede adelantarse a esta comprobación.
    int estado = 0;
    if (waitpid(gHijo, &estado, WNOHANG) == gHijo) {
        dispatch_source_cancel(gVigia);
        HijoTerminado(estado);
    }
}

static void LanzarHijo(void) {
    const char *home = getenv("HOME");
    if (home == NULL || home[0] == '\0') {
        struct passwd *pw = getpwuid(getuid());
        home = (pw != NULL && pw->pw_dir != NULL) ? pw->pw_dir : "/";
    }
    char python[PATH_MAX], arranque[PATH_MAX];
    snprintf(python, sizeof python, "%s/Library/Application Support/Tenca/venv/bin/python3", home);
    snprintf(arranque, sizeof arranque, "%s/Library/Application Support/Tenca/arranque.py", home);
    if (access(python, X_OK) != 0) InstalacionIncompleta("falta ~/Library/Application Support/Tenca/venv/bin/python3");
    if (access(arranque, R_OK) != 0) InstalacionIncompleta("falta ~/Library/Application Support/Tenca/arranque.py");

    // python3 arranque.py + los argumentos propios, sin los -psn_* que añadían las versiones viejas de LaunchServices.
    char **args = calloc((size_t)gArgc + 2, sizeof(char *));
    if (args == NULL) InstalacionIncompleta("sin memoria");
    int n = 0;
    args[n++] = python;
    args[n++] = arranque;
    for (int i = 1; i < gArgc; i++) {
        if (strncmp(gArgv[i], "-psn_", 5) != 0) args[n++] = gArgv[i];
    }
    args[n] = NULL;

    char pid[32];
    snprintf(pid, sizeof pid, "%d", (int)getpid());
    setenv("TENCA_LANZADOR", LANZADOR_VERSION, 1);
    setenv("TENCA_LANZADOR_PID", pid, 1);

    // El lanzador ignora las señales que reenvía (para que las atienda dispatch): el hijo las recibe con su acción por
    // defecto (si no, Python heredaría SIGINT y SIGTERM ignoradas) y con la máscara vacía. SIGUSR1 sí sigue ignorada
    // en el hijo: un «reabrir» en los primeros milisegundos, antes de que Python decida qué hacer con ella, lo mataría.
    posix_spawnattr_t atributos;
    posix_spawnattr_init(&atributos);
    sigset_t por_defecto, vacia;
    sigemptyset(&por_defecto);
    for (size_t i = 0; i < N_SENALES; i++) sigaddset(&por_defecto, kSenalesReenviadas[i]);
    sigemptyset(&vacia);
    posix_spawnattr_setsigdefault(&atributos, &por_defecto);
    posix_spawnattr_setsigmask(&atributos, &vacia);
    // Grupo propio (pgid = pid del hijo): la escalada de «Salir» y la limpieza al terminar llegan también a los
    // procesos que lance el servidor. No cambia el proceso responsable de los permisos (eso va por proceso).
    posix_spawnattr_setpgroup(&atributos, 0);
    posix_spawnattr_setflags(&atributos, POSIX_SPAWN_SETSIGDEF | POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETPGROUP);
    pid_t hijo = 0;
    int error = posix_spawn(&hijo, python, NULL, &atributos, args, environ);
    posix_spawnattr_destroy(&atributos);
    free(args);
    if (error != 0) {
        char detalle[PATH_MAX + 64];
        snprintf(detalle, sizeof detalle, "no se pudo lanzar %s (%s)", python, strerror(error));
        InstalacionIncompleta(detalle);
    }
    gHijo = hijo;
    gGrupo = hijo;
    VigilarHijo();
}

// Las señales llegan por dispatch (en la cola principal, sin las limitaciones de un manejador de señales) y se
// reenvían al hijo. SIG_IGN antes: si no, la acción por defecto mataría al lanzador antes de que dispatch la viera.
static void PrepararSenales(void) {
    signal(SIGUSR1, SIG_IGN);
    for (size_t i = 0; i < N_SENALES; i++) {
        int senal = kSenalesReenviadas[i];
        signal(senal, SIG_IGN);
        gSenales[i] = dispatch_source_create(DISPATCH_SOURCE_TYPE_SIGNAL, (uintptr_t)senal, 0,
                                             dispatch_get_main_queue());
        dispatch_source_set_event_handler(gSenales[i], ^{
            if (gHijo > 0) {
                kill(gHijo, senal);
            } else {
                exit(128 + senal);  // aún no hay hijo: nada que esperar
            }
        });
        dispatch_resume(gSenales[i]);
    }
}

@interface Delegado : NSObject <NSApplicationDelegate>
@end

@implementation Delegado

- (void)applicationDidFinishLaunching:(NSNotification *)aviso {
    LanzarHijo();
}

// Doble clic con Tenca ya abierta (o `open -a` otra vez): el hijo enseña su ventana al recibir SIGUSR1.
- (BOOL)applicationShouldHandleReopen:(NSApplication *)app hasVisibleWindows:(BOOL)visibles {
    if (gHijo > 0) kill(gHijo, SIGUSR1);
    return NO;
}

// Salir o cerrar la sesión: se le pide al hijo que termine y se contesta cuando lo hace (HijoTerminado).
- (NSApplicationTerminateReply)applicationShouldTerminate:(NSApplication *)app {
    if (gHijo <= 0) return NSTerminateNow;
    gSaliendo = YES;
    pid_t hijo = gHijo;
    kill(hijo, SIGTERM);
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, kSegundosAntesDeMatar * (int64_t)NSEC_PER_SEC),
                   dispatch_get_main_queue(), ^{
                       if (gHijo == hijo) kill(-hijo, SIGKILL);  // el grupo entero: un servidor colgado no
                                                                // deja vivos a sus hijos
                   });
    return NSTerminateLater;
}

- (void)applicationWillTerminate:(NSNotification *)aviso {
    exit(gCodigo);  // AppKit saldría con 0: el lanzador sale con el código del hijo
}

@end

int main(int argc, char *argv[]) {
    gArgc = argc;
    gArgv = argv;
    PrepararSenales();
    @autoreleasepool {
        NSApplication *app = [NSApplication sharedApplication];
        // Agente sin Dock ni menú (también LSUIElement en el Info.plist): la ventana es cosa del hijo.
        [app setActivationPolicy:NSApplicationActivationPolicyAccessory];
        static Delegado *delegado;  // NSApp.delegate es una referencia débil
        delegado = [[Delegado alloc] init];
        app.delegate = delegado;
        [app run];
    }
    return gCodigo;
}
