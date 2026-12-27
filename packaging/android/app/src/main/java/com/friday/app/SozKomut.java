package com.friday.app;

import java.util.Arrays;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;

/** "Hey Friday" panelinde FRIDAY'e gitmeden anlasilan sozler: bitir, uygulamayi ac, evet / hayir. Cumlenin tamami uymali;
 *  "alarmi kapat" ya da "Ali'yi ara, evet de" gibi cumleler buraya takilmaz. */
final class SozKomut {
    static final int YOK = 0, EVET = 1, HAYIR = -1;
    private static final Set<String> BITIR = set("bitir", "bitirelim", "tamam bitir", "konuşmayı bitir", "kapat", "kapan", "kendini kapat",
        "paneli kapat", "bu kadar", "tamam bu kadar", "yok bu kadar", "görüşürüz", "vazgeç", "vazgeçtim", "boş ver", "boşver", "sus");
    private static final Set<String> AC = set("uygulamayı aç", "uygulamada aç", "uygulamanı aç", "uygulama aç", "friday'i aç", "friday i aç",
        "fridayi aç", "friday aç", "friday uygulamasını aç", "sohbeti aç");
    // yalniz acik evet: "ara" ile "arama", "gonder" ile "gonderme" birbirine karisabildigi icin tek basina sayilmaz
    private static final Set<String> E = set("evet", "evet evet", "evet onaylıyorum", "onaylıyorum", "onayla", "evet onayla", "evet gönder",
        "evet ara", "evet arayabilirsin", "evet gönderebilirsin", "evet olur", "evet tamam", "tamam evet");
    private static final Set<String> H = set("hayır", "hayır hayır", "hayır onaylamıyorum", "onaylamıyorum", "onaylama", "hayır gönderme", "gönderme",
        "hayır arama", "arama", "iptal", "iptal et", "hayır iptal", "vazgeç", "vazgeçtim", "olmaz", "istemiyorum", "reddet", "dur", "bitir", "kapat");

    private SozKomut() { }

    private static Set<String> set(String... s) { return new HashSet<>(Arrays.asList(s)); }

    static String yalin(String t) {
        String s = String.valueOf(t).replace('\u2019', '\'').toLowerCase(new Locale("tr", "TR")).replaceAll("[.,!?…:;\"]", " ")
            .replaceAll("\\s+", " ").trim();
        return s.replaceFirst("^(hey |tamam )?(friday|fraydey|cuma) (?=(bitir|kapat|kapan|uygulama|evet|hayır))", "").replaceFirst(" (lütfen|friday|efendim)$", "");
    }

    static boolean bitir(String t) { return BITIR.contains(yalin(t)); }
    static boolean uygulamayiAc(String t) { return AC.contains(yalin(t)); }

    /** Onay sorusunun cevabi. Acik bir evet degilse evet sayilmaz. */
    static int onay(String t) {
        String s = yalin(t);
        return H.contains(s) ? HAYIR : E.contains(s) ? EVET : YOK;
    }
}
