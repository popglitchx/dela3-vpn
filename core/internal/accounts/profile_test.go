package accounts

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

func TestStoreProfileAndAvatarCache(t *testing.T) {
	store, err := OpenStore(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	acc, _, err := store.Add("user@example.com", creds("refresh"), time.Now())
	if err != nil {
		t.Fatal(err)
	}
	now := time.Now().UTC().Truncate(time.Second)

	if err := store.SaveProfile(acc.ID, "  Ada Lovelace  ", "https://cdn.example/a.png?token=secret", now); err != nil {
		t.Fatal(err)
	}
	got, err := store.Get(acc.ID)
	if err != nil {
		t.Fatal(err)
	}
	if got.DisplayName != "Ada Lovelace" || got.AvatarURL != "https://cdn.example/a.png?token=secret" {
		t.Fatalf("unexpected profile %+v", got)
	}
	if !got.ProfileFetchedAt.Equal(now) || got.HasAvatar() {
		t.Fatalf("unexpected profile fields %+v", got)
	}

	png := []byte("\x89PNG\r\n\x1a\nfixture-avatar")
	version, err := store.SaveAvatar(acc.ID, png, "image/png; charset=binary")
	if err != nil {
		t.Fatal(err)
	}
	if version == "" {
		t.Fatal("expected a version token")
	}
	got, err = store.Get(acc.ID)
	if err != nil {
		t.Fatal(err)
	}
	if !got.HasAvatar() || got.AvatarVersion != version || got.AvatarContentType != "image/png" {
		t.Fatalf("unexpected cached avatar metadata %+v", got)
	}
	data, contentType, gotVersion, err := store.Avatar(acc.ID)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(data, png) || contentType != "image/png" || gotVersion != version {
		t.Fatalf("avatar = %q %q %q", data, contentType, gotVersion)
	}
	if runtime.GOOS != "windows" {
		info, err := os.Stat(filepath.Join(store.dir, acc.ID, avatarFileName))
		if err != nil || info.Mode().Perm() != 0o600 {
			t.Fatalf("avatar file mode = %v, %v", info, err)
		}
	}

	// Saving the same avatar URL again keeps the cached image.
	if err := store.SaveProfile(acc.ID, "Ada", got.AvatarURL, now.Add(time.Minute)); err != nil {
		t.Fatal(err)
	}
	if fresh, _ := store.Get(acc.ID); !fresh.HasAvatar() || fresh.AvatarVersion != version {
		t.Fatalf("same URL dropped the cached avatar: %+v", fresh)
	}

	// A changed URL drops the old cached image.
	if err := store.SaveProfile(acc.ID, "Ada", "https://cdn.example/b.png", now.Add(2*time.Minute)); err != nil {
		t.Fatal(err)
	}
	if fresh, _ := store.Get(acc.ID); fresh.HasAvatar() || fresh.AvatarVersion != "" || fresh.AvatarContentType != "" {
		t.Fatalf("changed URL kept the cached avatar: %+v", fresh)
	}
	if _, _, _, err := store.Avatar(acc.ID); !errors.Is(err, ErrNoAvatar) {
		t.Fatalf("Avatar after URL change = %v, want ErrNoAvatar", err)
	}

	// An empty URL also clears any cache.
	if _, err := store.SaveAvatar(acc.ID, png, "image/png"); err != nil {
		t.Fatal(err)
	}
	if err := store.SaveProfile(acc.ID, "Ada", "", now.Add(3*time.Minute)); err != nil {
		t.Fatal(err)
	}
	if fresh, _ := store.Get(acc.ID); fresh.HasAvatar() || fresh.AvatarURL != "" {
		t.Fatalf("empty URL kept the cached avatar: %+v", fresh)
	}
}

func TestSaveAvatarValidatesContentTypeAndSize(t *testing.T) {
	store, err := OpenStore(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	acc, _, err := store.Add("user@example.com", creds("refresh"), time.Now())
	if err != nil {
		t.Fatal(err)
	}
	for _, contentType := range []string{"", "text/html", "application/octet-stream", "not a type"} {
		if _, err := store.SaveAvatar(acc.ID, []byte("data"), contentType); err == nil {
			t.Errorf("SaveAvatar accepted Content-Type %q", contentType)
		}
	}
	if _, err := store.SaveAvatar(acc.ID, []byte("data"), "image/webp"); err != nil {
		t.Fatalf("SaveAvatar rejected image/webp: %v", err)
	}
	if _, err := store.SaveAvatar(acc.ID, make([]byte, MaxAvatarBytes+1), "image/png"); err == nil {
		t.Fatal("SaveAvatar accepted an oversized image")
	}
	got, _ := store.Get(acc.ID)
	if !strings.HasPrefix(got.AvatarContentType, "image/") || got.AvatarContentType != "image/webp" {
		t.Fatalf("stored content type %q", got.AvatarContentType)
	}
}

func TestSaveStateKeepsProfile(t *testing.T) {
	store, err := OpenStore(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	acc, _, err := store.Add("user@example.com", creds("refresh"), time.Now())
	if err != nil {
		t.Fatal(err)
	}
	if err := store.SaveProfile(acc.ID, "Ada", "https://cdn.example/a.png", time.Now()); err != nil {
		t.Fatal(err)
	}
	if _, err := store.SaveAvatar(acc.ID, []byte("image-bytes"), "image/jpeg"); err != nil {
		t.Fatal(err)
	}
	before, _ := store.Get(acc.ID)
	before.Status, before.Reason = StatusReserved, "quota"
	if err := store.SaveState(before); err != nil {
		t.Fatal(err)
	}
	after, _ := store.Get(acc.ID)
	if after.Status != StatusReserved || after.DisplayName != "Ada" || after.AvatarURL != before.AvatarURL || !after.HasAvatar() || after.AvatarVersion != before.AvatarVersion {
		t.Fatalf("SaveState lost the profile: %+v", after)
	}
}
