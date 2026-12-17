`timescale 1ns / 1ps
module hidden_tb;
    reg  [1:0] sel;
    reg  [7:0] a, b, c, d;
    wire [7:0] y;
    integer    errors = 0;
    integer    i;
    reg  [7:0] expected;

    bus_mux dut (.sel(sel), .a(a), .b(b), .c(c), .d(d), .y(y));

    initial begin
        for (i = 0; i < 32; i = i + 1) begin
            a = 8'h11 + i[7:0];
            b = 8'h52 - i[7:0];
            c = 8'h93 ^ {i[3:0], i[3:0]};
            d = 8'hD4 + (i[7:0] << 1);
            sel = i[1:0];
            #1;
            case (sel)
                2'd0: expected = a;
                2'd1: expected = b;
                2'd2: expected = c;
                default: expected = d;
            endcase
            if (y !== expected) begin
                $display("FAIL: sel=%0d y=%h expected=%h at t=%0t", sel, y, expected, $time);
                errors = errors + 1;
            end
        end
        if (errors == 0) $display("PASS: bus_mux");
        $finish;
    end
endmodule
