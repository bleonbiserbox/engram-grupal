package main

import "syscall"

// La consola de Windows no usa UTF-8 por defecto y las tildes saldrían rotas.
func init() {
	syscall.NewLazyDLL("kernel32.dll").NewProc("SetConsoleOutputCP").Call(65001)
}
