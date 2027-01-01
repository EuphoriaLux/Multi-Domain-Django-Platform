package com.facebook.katana;

import android.content.Intent;
import android.os.Bundle;
import android.util.Base64;
import android.util.Log;
import android.widget.Button;

public class ProxyAuth extends android.app.Activity {
    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        Log.i("STANDIN", "asked by " + getCallingPackage() + " " + getIntent().getExtras().keySet()
            + " client_id=" + getIntent().getStringExtra("client_id") + " scope=" + getIntent().getStringExtra("scope"));
        Button button = new Button(this);
        button.setText("Continue as Lea");
        button.setOnClickListener(v -> {
            String person = Base64.encodeToString("{\"user_id\":\"42\",\"algorithm\":\"HMAC-SHA256\"}".getBytes(), Base64.URL_SAFE | Base64.NO_WRAP);
            setResult(RESULT_OK, new Intent().putExtra("access_token", "stand-in-token").putExtra("expires_in", "5000")
                .putExtra("granted_scopes", "public_profile,email").putExtra("signed_request", "x." + person));
            finish();
        });
        Button code = new Button(this);
        code.setText("Answer with a code");
        code.setOnClickListener(v -> {
            setResult(RESULT_OK, new Intent().putExtra("code", "made-up-code"));
            finish();
        });
        android.widget.LinearLayout both = new android.widget.LinearLayout(this);
        both.setOrientation(android.widget.LinearLayout.VERTICAL);
        both.addView(button); both.addView(code);
        setContentView(both);
    }
}
