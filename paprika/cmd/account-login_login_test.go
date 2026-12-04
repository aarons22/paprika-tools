package cmd

import (
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestPaprikaLoginSendsFormAndBasicAuth(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		user, pass, ok := r.BasicAuth()
		if r.Header.Get("Content-Type") != "application/x-www-form-urlencoded" ||
			r.FormValue("email") != "a+b@example.com" || r.FormValue("password") != "p&ss word" ||
			!ok || user != "a+b@example.com" || pass != "p&ss word" {
			w.WriteHeader(http.StatusBadRequest)
			w.Write([]byte(`{"error":{"message":"Invalid email address."}}`))
			return
		}
		w.Write([]byte(`{"result":{"token":"tok123"}}`))
	}))
	defer srv.Close()
	loginURL = srv.URL

	token, err := paprikaLogin("a+b@example.com", "p&ss word")
	if err != nil || token != "tok123" {
		t.Fatalf("got %q, %v", token, err)
	}
	if _, err := paprikaLogin("wrong@example.com", "x"); err == nil {
		t.Fatal("expected an error for a rejected login")
	}
}
