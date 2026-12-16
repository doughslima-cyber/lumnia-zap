package main

import (
	"testing"

	"go.mau.fi/whatsmeow/types"
)

func TestResolverMencoes(t *testing.T) {
	ps := []types.GroupParticipant{{
		JID:         types.JID{User: "200278636818523", Server: types.HiddenUserServer},
		PhoneNumber: types.JID{User: "5511999990000", Server: types.DefaultUserServer},
		LID:         types.JID{User: "200278636818523", Server: types.HiddenUserServer},
	}}
	txt, jids := resolverMencoes("oi @5511999990000, tudo bem?", ps)
	if txt != "oi @200278636818523, tudo bem?" || len(jids) != 1 || jids[0] != "200278636818523@lid" {
		t.Fatalf("telefone para lid do grupo: %q %v", txt, jids)
	}
	txt, jids = resolverMencoes("@195768971468851 e @195768971468851", nil)
	if txt != "@195768971468851 e @195768971468851" || len(jids) != 1 || jids[0] != "195768971468851@lid" {
		t.Fatalf("lid sem grupo: %q %v", txt, jids)
	}
	_, jids = resolverMencoes("@5582999998888", nil)
	if len(jids) != 1 || jids[0] != "5582999998888@s.whatsapp.net" {
		t.Fatalf("telefone sem grupo: %v", jids)
	}
	if _, jids = resolverMencoes("sem menção, email a@b.com", nil); jids != nil {
		t.Fatalf("não devia mencionar: %v", jids)
	}
}
