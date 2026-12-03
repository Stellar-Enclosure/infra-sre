package top.egon.baseline;

final class RequiredEnv {
    static final String CA_CERT = "/etc/baseline/trust/ca.crt";

    private RequiredEnv() {
    }

    static String get(String name) {
        var value = System.getenv(name);
        if (value == null || value.isBlank()) {
            throw new IllegalStateException("Missing configuration " + name);
        }
        return value;
    }
}
