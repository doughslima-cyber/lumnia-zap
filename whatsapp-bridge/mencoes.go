package main

import (
	"context"
	"regexp"
	"strings"
	"time"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/types"
)

// Menções: "@<número>" ou "@<lid>" no texto vira menção de verdade (tag azul e
// notificação). O WhatsApp só marca quem vem em ContextInfo.MentionedJID, e o
// texto precisa trazer "@<user>" do mesmo JID.
var reMencao = regexp.MustCompile(`@(\d{8,20})\b`)

// resolverMencoes troca cada "@<dígitos>" pelo JID do participante (quando acha
// no grupo) e devolve o texto ajustado e a lista de JIDs mencionados.
func resolverMencoes(texto string, participantes []types.GroupParticipant) (string, []string) {
	achados := reMencao.FindAllStringSubmatch(texto, -1)
	if len(achados) == 0 {
		return texto, nil
	}
	vistos := map[string]bool{}
	var jids []string
	for _, m := range achados {
		digitos := m[1]
		var alvo types.JID
		for _, p := range participantes {
			if p.JID.User == digitos || p.PhoneNumber.User == digitos || p.LID.User == digitos {
				alvo = p.JID
				break
			}
		}
		if alvo.User == "" {
			if len(digitos) >= 15 {
				alvo = types.JID{User: digitos, Server: types.HiddenUserServer}
			} else {
				alvo = types.JID{User: digitos, Server: types.DefaultUserServer}
			}
		}
		if alvo.User != digitos {
			texto = strings.ReplaceAll(texto, "@"+digitos, "@"+alvo.User)
		}
		s := alvo.ToNonAD().String()
		if !vistos[s] {
			vistos[s] = true
			jids = append(jids, s)
		}
	}
	return texto, jids
}

// mencoesDaMensagem busca os participantes quando o destino é grupo.
func mencoesDaMensagem(client *whatsmeow.Client, destino types.JID, texto string) (string, []string) {
	if !reMencao.MatchString(texto) {
		return texto, nil
	}
	var participantes []types.GroupParticipant
	if destino.Server == types.GroupServer {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		if info, err := client.GetGroupInfo(ctx, destino); err == nil && info != nil {
			participantes = info.Participants
		}
	}
	return resolverMencoes(texto, participantes)
}
