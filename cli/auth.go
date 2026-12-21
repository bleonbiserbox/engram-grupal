package main

import (
	"bufio"
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"sync/atomic"
	"time"

	"golang.org/x/term"
)

type authResult struct {
	name, role, key string
	err             error // la clave no se pudo verificar (certificado, red); no es una clave mala
}

const successPage = `<!doctype html><html lang="es"><meta charset="utf-8"><title>engram-cli</title>
<body style="font-family:system-ui;max-width:32rem;margin:4rem auto;padding:0 1rem">
<h1>Listo</h1><p>engram-cli quedó conectado. Ya puedes cerrar esta pestaña.</p></body></html>`

// callbackHandler recibe la clave que envía la página /cli-auth. Solo acepta una conexión válida.
func callbackHandler(state string, port int, verify func(key string) (name, role string, err error), done chan<- authResult) http.Handler {
	var used atomic.Bool
	mux := http.NewServeMux()
	mux.HandleFunc("/callback", func(w http.ResponseWriter, r *http.Request) {
		if r.Host != fmt.Sprintf("127.0.0.1:%d", port) { // evita DNS rebinding
			http.Error(w, "host no permitido", http.StatusForbidden)
			return
		}
		if r.Method != http.MethodPost {
			w.Header().Set("Allow", "POST")
			http.Error(w, "usa POST", http.StatusMethodNotAllowed)
			return
		}
		if used.Load() {
			http.Error(w, "ya conectado", http.StatusConflict)
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, 4096)
		if err := r.ParseForm(); err != nil {
			http.Error(w, "petición inválida", http.StatusBadRequest)
			return
		}
		if subtle.ConstantTimeCompare([]byte(r.PostForm.Get("state")), []byte(state)) != 1 {
			http.Error(w, "state inválido", http.StatusForbidden)
			return
		}
		key := strings.TrimSpace(r.PostForm.Get("key"))
		name, role, err := verify(key)
		if err != nil {
			var rejected *apiError
			if errors.As(err, &rejected) && rejected.status == 401 {
				http.Error(w, "clave rechazada", http.StatusUnauthorized)
				return
			}
			// la clave puede ser buena: el fallo es de engram-cli al hablar con el servicio
			http.Error(w, "engram-cli no pudo verificar la clave. Mira el mensaje en la terminal.", http.StatusBadGateway)
			select {
			case done <- authResult{err: err}:
			default:
			}
			return
		}
		if !used.CompareAndSwap(false, true) {
			http.Error(w, "ya conectado", http.StatusConflict)
			return
		}
		done <- authResult{name: name, role: role, key: key}
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("Cache-Control", "no-store")
		fmt.Fprint(w, successPage)
	})
	return mux
}

func openBrowser(target string) error {
	switch runtime.GOOS {
	case "windows":
		return exec.Command("rundll32", "url.dll,FileProtocolHandler", target).Start()
	case "darwin":
		return exec.Command("open", target).Start()
	default:
		return exec.Command("xdg-open", target).Start()
	}
}

// readKey lee una clave de una línea (de una tubería: `echo $CLAVE | engram-cli auth --terminal`).
func readKey(r io.Reader, prompt string) (string, error) {
	fmt.Fprint(os.Stderr, prompt)
	line, err := bufio.NewReader(r).ReadString('\n')
	if err != nil && line == "" {
		return "", errors.New("no llegó ninguna clave")
	}
	key := strings.TrimSpace(line)
	if key == "" {
		return "", errors.New("la clave está vacía")
	}
	return key, nil
}

// runTerminalAuth pide la clave en la terminal, sin eco, y la guarda si el servicio la acepta. Funciona por SSH.
func runTerminalAuth(base, ca string) error {
	var key string
	var err error
	if term.IsTerminal(int(os.Stdin.Fd())) {
		fmt.Fprint(os.Stderr, "Clave (no se muestra): ")
		var raw []byte
		raw, err = term.ReadPassword(int(os.Stdin.Fd()))
		fmt.Fprintln(os.Stderr)
		key = strings.TrimSpace(string(raw))
		if err == nil && key == "" {
			err = errors.New("la clave está vacía")
		}
	} else {
		key, err = readKey(os.Stdin, "")
	}
	if err != nil {
		return err
	}
	var me struct {
		Name string `json:"name"`
		Role string `json:"role"`
	}
	if err := api(config{URL: base, Key: key, CA: ca}, "GET", "/api/me", nil, nil, &me); err != nil {
		hint := ""
		if strings.Contains(err.Error(), "certificate") {
			hint = "\nSi el servicio usa un certificado propio, repite con --ca ruta\\ca.crt"
		}
		return fmt.Errorf("no se pudo verificar la clave: %w%s", err, hint)
	}
	if err := saveConfig(config{URL: base, Key: key, CA: ca}); err != nil {
		return fmt.Errorf("conectado, pero no se pudo guardar la sesión: %w", err)
	}
	fmt.Printf("Conectado como %s (%s).\n", me.Name, me.Role)
	return nil
}

func runAuth(base, ca string, open bool) error {
	if _, err := newClient(ca); err != nil {
		return err
	}
	verify := func(key string) (string, string, error) {
		var me struct {
			Name string `json:"name"`
			Role string `json:"role"`
		}
		err := api(config{URL: base, Key: key, CA: ca}, "GET", "/api/me", nil, nil, &me)
		return me.Name, me.Role, err
	}
	raw := make([]byte, 32)
	if _, err := rand.Read(raw); err != nil {
		return err
	}
	state := hex.EncodeToString(raw)
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return err
	}
	port := ln.Addr().(*net.TCPAddr).Port
	done := make(chan authResult, 1)
	srv := &http.Server{Handler: callbackHandler(state, port, verify, done), ReadHeaderTimeout: 10 * time.Second}
	go srv.Serve(ln)

	// el state y el puerto van en el fragmento: no llegan al servidor ni a sus registros
	target := base + "/cli-auth#" + url.Values{"port": {fmt.Sprint(port)}, "state": {state}}.Encode()
	fmt.Println("Abriendo el navegador. Si no se abre, visita:\n  " + target)
	if open {
		if err := openBrowser(target); err != nil {
			fmt.Println("No pude abrir el navegador:", err)
		}
	}
	fmt.Println("Esperando la clave (5 minutos)...")

	select {
	case res := <-done:
		if res.err != nil {
			srv.Close()
			hint := ""
			if strings.Contains(res.err.Error(), "certificate") {
				hint = "\nSi el servicio usa un certificado propio, repite con --ca ruta\\ca.crt"
			}
			return fmt.Errorf("no se pudo verificar la clave: %w%s", res.err, hint)
		}
		ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancel()
		srv.Shutdown(ctx) // deja terminar de enviar la página de éxito
		if err := saveConfig(config{URL: base, Key: res.key, CA: ca}); err != nil {
			return fmt.Errorf("conectado, pero no se pudo guardar la sesión: %w", err)
		}
		fmt.Printf("Conectado como %s (%s).\n", res.name, res.role)
		return nil
	case <-time.After(5 * time.Minute):
		srv.Close()
		return errors.New("tiempo agotado: no llegó ninguna clave")
	}
}
